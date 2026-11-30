"""The survey at the end of a bill check: storing answers, the survey lock, the public results numbers and the
reminder emails. Only survey answers are kept; the bill is deleted when its survey is submitted.
"""
import logging
import threading
import time
from datetime import date, datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal

from fastapi import HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.errors import SurveyRequired
from app.models.bill_record import BillRecord
from app.models.flag_record import FlagRecord
from app.models.survey import COMPLETED_OUTCOMES, OPEN_STATUSES, SurveyResponse, status_for
from app.models.user import User
from app.schemas.survey import PublicStats, SurveyIn, SurveyMine, SurveyOut, SurveyStart, SurveyUpdate
from app.services.retention import delete_bills

log = logging.getLogger("candorify.survey")

NOT_FOUND = "Survey not found"
ALREADY_DONE = "This survey is already complete, so it can't be changed."
ACCURACY_GOAL = 0.95


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def aware(dt: datetime | None) -> datetime | None:
    """SQLite gives back naive UTC datetimes, Postgres aware ones: make them comparable."""
    if dt is None:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


# ---------- the survey lock ----------
def pending_survey(db: Session, user: User) -> SurveyResponse | None:
    """The oldest check whose survey the user still has to submit, or None."""
    return db.scalar(select(SurveyResponse)
                     .where(SurveyResponse.user_id == user.id, SurveyResponse.status == "needed")
                     .order_by(SurveyResponse.id).limit(1))


def require_no_pending_survey(db: Session, user: User) -> None:
    """Starting a new bill check is blocked (409 survey_required) until the last check's survey is in."""
    if pending_survey(db, user) is not None:
        raise SurveyRequired()


# ---------- storing answers ----------
def own_survey(db: Session, user: User, survey_id: int) -> SurveyResponse:
    row = db.get(SurveyResponse, survey_id)
    if row is None or row.user_id != user.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, NOT_FOUND)
    return row


def start_survey(db: Session, user: User, body: SurveyStart) -> SurveyResponse:
    """The user reached the survey step of a check: from now on the survey is required. Safe to call twice."""
    bill = db.get(BillRecord, body.bill_id)
    if bill is None or bill.user_id != user.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Bill not found")
    row = db.scalar(select(SurveyResponse).where(SurveyResponse.user_id == user.id, SurveyResponse.status == "needed",
                                                 SurveyResponse.bill_id == bill.id))
    if row is not None:
        if body.provider_name:
            row.provider_name = body.provider_name
        if body.flags_found is not None:
            row.flags_found = body.flags_found
        db.commit()
        return row
    flags = body.flags_found
    if flags is None:
        flags = db.scalar(select(func.count()).select_from(FlagRecord).where(FlagRecord.bill_id == bill.id)) or 0
    created = aware(bill.created_at)
    row = SurveyResponse(user_id=user.id, bill_id=bill.id, provider_name=body.provider_name,
                         check_date=created.date() if created else date.today(), status="needed",
                         flags_found=int(flags), amount_saved=Decimal("0"))
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def _apply(row: SurveyResponse, body: SurveyIn | SurveyUpdate) -> None:
    flags_found = row.flags_found or 0
    if body.flags_confirmed is not None and body.flags_confirmed > flags_found:
        raise HTTPException(422,
                            f"You can't confirm more items than we flagged ({flags_found}).")
    row.provider_outcome = body.provider_outcome
    row.status = status_for(body.provider_outcome)
    row.amount_saved = body.amount_saved
    row.flags_confirmed = body.flags_confirmed
    for field in ("helped_understand", "english_first_language", "ui_language"):
        value = getattr(body, field)
        if value is not None:      # a later follow-up doesn't erase the earlier answers
            setattr(row, field, value)


def submit_survey(db: Session, user: User, body: SurveyIn) -> SurveyResponse:
    """POST /api/survey/follow-up. Saves the answers and deletes the bill they're about."""
    if body.survey_id is not None:
        row = own_survey(db, user, body.survey_id)
    elif body.bill_id is not None:
        row = db.scalar(select(SurveyResponse).where(SurveyResponse.user_id == user.id,
                                                     SurveyResponse.status == "needed",
                                                     SurveyResponse.bill_id == body.bill_id))
        if row is None:   # the survey step was never recorded (e.g. a network blip): record it now
            row = start_survey(db, user, SurveyStart(bill_id=body.bill_id, flags_found=body.flags_found))
    else:
        row = pending_survey(db, user)
        if row is None:   # a follow-up without a check on record (e.g. a check done before surveys were saved)
            row = SurveyResponse(user_id=user.id, status="needed", check_date=date.today(),
                                 flags_found=body.flags_found or 0, amount_saved=Decimal("0"))
            db.add(row)
    if row.status == "completed":
        raise HTTPException(status.HTTP_409_CONFLICT, ALREADY_DONE)

    if row.status == "needed" and body.flags_found is not None:
        row.flags_found = body.flags_found      # the flags the user actually saw on the Review step
    rated = body.flags_accurate + body.flags_inaccurate + body.flags_unsure
    if rated > (row.flags_found or 0):
        raise HTTPException(422,
                            f"You rated {rated} suggestions, but we only flagged {row.flags_found or 0}.")
    first_time = row.status == "needed"
    _apply(row, body)
    if row.submitted_at is None:
        row.submitted_at = utcnow()
    if first_time or rated:      # a later follow-up without ratings keeps the ratings from the end of the check
        row.flags_accurate, row.flags_inaccurate, row.flags_unsure = (
            body.flags_accurate, body.flags_inaccurate, body.flags_unsure)
    for field in ("missed_errors", "helped", "satisfaction", "estimated_savings"):
        value = getattr(body, field)
        if value is not None:
            setattr(row, field, value)

    # Privacy: once the survey is in, the bill is deleted (only these answers are kept).
    if row.bill_id is not None:
        bill = db.get(BillRecord, row.bill_id)
        if bill is not None and bill.user_id == user.id:
            delete_bills(db, [bill.id])
        row.bill_id = None        # the bill is gone; the answers stand on their own
    try:
        db.commit()
    except Exception:
        db.rollback()
        raise
    db.refresh(row)
    clear_stats_cache()
    return row


def update_survey(db: Session, user: User, survey_id: int, body: SurveyUpdate) -> SurveyResponse:
    """PATCH /api/survey/{id}: only a "waiting" or "not contacted" answer can still change."""
    row = own_survey(db, user, survey_id)
    if row.status not in OPEN_STATUSES:
        detail = ALREADY_DONE if row.status == "completed" else "Please submit this survey first."
        raise HTTPException(status.HTTP_409_CONFLICT, detail)
    _apply(row, body)
    db.commit()
    db.refresh(row)
    clear_stats_cache()
    return row


def my_surveys(db: Session, user: User) -> SurveyMine:
    rows = list(db.scalars(select(SurveyResponse).where(SurveyResponse.user_id == user.id)
                           .order_by(SurveyResponse.id.desc())))
    needed = [r for r in rows if r.status == "needed"]
    submitted = [r for r in rows if r.status != "needed"]
    latest = max(submitted, key=lambda r: (aware(r.updated_at) or aware(r.submitted_at) or utcnow(), r.id),
                 default=None)
    return SurveyMine(
        survey_required=bool(needed),
        required=SurveyOut.model_validate(needed[-1]) if needed else None,   # oldest first
        latest=SurveyOut.model_validate(latest) if latest else None,
        responses=[SurveyOut.model_validate(r) for r in rows],
        reminders_opt_out=bool(user.reminders_opt_out),
    )


# ---------- public results numbers ----------
_cache: dict = {"at": 0.0, "value": None}
_cache_lock = threading.Lock()


def clear_stats_cache() -> None:
    with _cache_lock:
        _cache["value"] = None


def _rate(part: float, whole: float) -> float | None:
    return round(part / whole, 4) if whole else None


def _money(v: Decimal) -> Decimal:
    return Decimal(v).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def compute_stats(db: Session) -> PublicStats:
    """Every number comes from submitted surveys (status != needed). Nothing is made up or hardcoded."""
    rows = list(db.scalars(select(SurveyResponse).where(SurveyResponse.status != "needed")))
    completed = [r for r in rows if r.provider_outcome in COMPLETED_OUTCOMES]

    # Accuracy: of the items we flagged on completed checks, how many the provider actually corrected.
    with_flags = [r for r in completed if (r.flags_found or 0) > 0]
    found = sum(r.flags_found or 0 for r in with_flags)
    confirmed = sum(min(r.flags_confirmed or 0, r.flags_found or 0) for r in with_flags)
    accuracy = _rate(confirmed, found)

    accurate = sum(r.flags_accurate or 0 for r in rows)
    inaccurate = sum(r.flags_inaccurate or 0 for r in rows)

    helped_answers = [r for r in rows if r.helped_understand is not None]
    saved = [r for r in completed if (r.amount_saved or 0) > 0]
    total_saved = sum((Decimal(r.amount_saved) for r in saved), Decimal("0"))

    non_native = [r for r in rows if r.english_first_language is False]
    by_language: dict[str, int] = {}
    for r in non_native:
        key = r.ui_language or "unknown"
        by_language[key] = by_language.get(key, 0) + 1

    return PublicStats(
        total_responses=len(rows),
        completed_responses=len(completed),
        accuracy_rate=accuracy,
        accuracy_goal=ACCURACY_GOAL,
        error_rate=round(1 - accuracy, 4) if accuracy is not None else None,
        accuracy_flags_found=found,
        accuracy_flags_confirmed=confirmed,
        patient_rated_accuracy=_rate(accurate, accurate + inaccurate),
        patient_rated_flags=accurate + inaccurate,
        helped_rate=_rate(sum(1 for r in helped_answers if r.helped_understand), len(helped_answers)),
        helped_answers=len(helped_answers),
        saved_rate=_rate(len(saved), len(completed)),
        total_dollars_saved=_money(total_saved),
        average_saved=_money(total_saved / len(saved)) if saved else None,
        responses_with_savings=len(saved),
        non_native_english_assisted=len(non_native),
        non_native_by_language=dict(sorted(by_language.items())),
        early_results=len(completed) < settings.EARLY_RESULTS_MIN,
        early_results_min=settings.EARLY_RESULTS_MIN,
        last_updated=utcnow(),
    )


def public_stats(db: Session) -> PublicStats:
    """compute_stats, recomputed at most every STATS_CACHE_SECONDS (a new survey clears the cache)."""
    with _cache_lock:
        if _cache["value"] is not None and time.monotonic() - _cache["at"] < settings.STATS_CACHE_SECONDS:
            return _cache["value"]
    value = compute_stats(db)
    with _cache_lock:
        _cache.update(at=time.monotonic(), value=value)
    return value


# ---------- reminder emails ----------
def due_reminders(db: Session, now: datetime | None = None) -> dict[int, list[SurveyResponse]]:
    """user id -> their open surveys that are due a reminder now. A reminder is due REMINDER_INTERVAL_DAYS after
    the survey was submitted (or after the last reminder), at most REMINDER_MAX times, never after the user
    unsubscribed, and never once the survey is completed."""
    now = now or utcnow()
    interval = timedelta(days=settings.REMINDER_INTERVAL_DAYS)
    rows = db.scalars(select(SurveyResponse).join(User, User.id == SurveyResponse.user_id)
                      .where(SurveyResponse.status.in_(OPEN_STATUSES),
                             SurveyResponse.reminder_count < settings.REMINDER_MAX,
                             (User.reminders_opt_out.is_(None)) | (User.reminders_opt_out.is_(False)))
                      .order_by(SurveyResponse.id))
    due: dict[int, list[SurveyResponse]] = {}
    for r in rows:
        since = aware(r.last_reminder_at) or aware(r.submitted_at) or aware(r.created_at)
        if since is not None and now - since >= interval:
            due.setdefault(r.user_id, []).append(r)
    return due


def send_reminders(db: Session, now: datetime | None = None) -> "ReminderRun":
    """Emails every user who has a reminder due (one email per user, however many open checks they have)."""
    from app.schemas.survey import ReminderRun
    from app.services.email import email_enabled, reminder_email, send_email

    now = now or utcnow()
    due = due_reminders(db, now)
    if not email_enabled():
        return ReminderRun(due=len(due), sent=0, failed=0, skipped_reason="Email is not set up (EMAIL_API_KEY)")
    sent = failed = 0
    for user_id, rows in due.items():
        user = db.get(User, user_id)
        if user is None:
            continue
        subject, body_html, body_text = reminder_email(user.full_name, user.id)
        if not send_email(user.email, user.full_name, subject, body_html, body_text):
            failed += 1
            continue
        for r in rows:
            r.reminder_count = (r.reminder_count or 0) + 1
            r.last_reminder_at = now
        db.commit()   # per user, so a crash later never re-sends to someone already emailed
        sent += 1
    log.info("Survey reminders: %d due, %d sent, %d failed", len(due), sent, failed)
    return ReminderRun(due=len(due), sent=sent, failed=failed)


def unsubscribe(db: Session, user_id: int) -> None:
    user = db.get(User, user_id)
    if user is not None and not user.reminders_opt_out:
        user.reminders_opt_out = True
        db.commit()