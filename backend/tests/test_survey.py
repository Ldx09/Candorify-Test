"""Survey answers, the survey lock, the public results numbers and reminder emails. FAKE data only;
no email is really sent (Brevo is faked). Run: pytest -q tests/test_survey.py"""
import os
import tempfile
import uuid
from datetime import timedelta
from decimal import Decimal

os.environ.setdefault("DATABASE_URL", "sqlite:///" + os.path.join(tempfile.mkdtemp(), "t.db"))
os.environ.setdefault("JWT_SECRET", "test-secret-test-secret-test-secret-123")

import pytest
from fastapi.testclient import TestClient

import server
from app.core.config import settings
from app.core.database import SessionLocal
from app.core.security import create_purpose_token
from app.models.bill_record import BillRecord
from app.models.survey import SurveyResponse
from app.services import email as email_mod
from app.services import survey as svc

CRON = "cron-secret-cron-secret-cron-secret"


@pytest.fixture(scope="module")
def client():
    with TestClient(server.app) as c:
        yield c


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    svc.clear_stats_cache()
    monkeypatch.setattr(settings, "INTERNAL_CRON_SECRET", CRON)
    with SessionLocal() as db:            # every test starts with an empty results page
        db.query(SurveyResponse).delete()
        db.commit()
    yield


def signup(client, name=None):
    email = f"user-{uuid.uuid4().hex[:10]}@example.com"
    r = client.post("/api/auth/register", json={"email": email, "password": "password123", "full_name": name})
    assert r.status_code == 201, r.text
    return {"Authorization": "Bearer " + r.json()["access_token"]}, email


def sample_check(client, h, sample_id="BILL-001"):
    r = client.post("/api/upload/sample", json={"sample_id": sample_id}, headers=h)
    assert r.status_code == 201, r.text
    return r.json()["bill"]["id"], len(r.json()["flags"]["flags"])


def reach_survey(client, h, provider="Sample Hospital"):
    bill_id, flags = sample_check(client, h)
    r = client.post("/api/survey/start", json={"bill_id": bill_id, "provider_name": provider}, headers=h)
    assert r.status_code == 200, r.text
    return bill_id, flags, r.json()


def submit(client, h, **answers):
    body = {"provider_outcome": "waiting", "helped_understand": True, "english_first_language": True,
            "ui_language": "en", **answers}
    return client.post("/api/survey/follow-up", json=body, headers=h)


# ---------- storing answers ----------
def test_survey_step_locks_new_checks_until_submitted(client):
    h, _ = signup(client)
    assert client.get("/api/survey/mine", headers=h).json()["survey_required"] is False
    bill_id, flags, row = reach_survey(client, h)
    assert row["status"] == "needed" and row["flags_found"] == flags > 0
    assert row["provider_name"] == "Sample Hospital" and row["check_date"]

    mine = client.get("/api/survey/mine", headers=h).json()
    assert mine["survey_required"] is True and mine["required"]["id"] == row["id"]
    for path, body in [("/api/upload/sample", {"sample_id": "BILL-002"}), ("/api/bills/sample", {}),
                       ("/api/upload/photo-text", {"pages": [["Office visit 10.00"]]})]:
        r = client.post(path, json=body, headers=h)
        assert r.status_code == 409 and r.json()["code"] == "survey_required", path

    r = submit(client, h, bill_id=bill_id, provider_outcome="not_contacted", flags_accurate=1)
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "not_contacted" and r.json()["submitted_at"]
    assert client.get(f"/api/bills/{bill_id}", headers=h).status_code == 404    # the bill is deleted
    assert client.get("/api/survey/mine", headers=h).json()["survey_required"] is False
    assert client.post("/api/upload/sample", json={"sample_id": "BILL-002"}, headers=h).status_code == 201


def test_start_is_idempotent_and_only_for_own_bills(client):
    h, _ = signup(client)
    other, _ = signup(client)
    bill_id, _, row = reach_survey(client, h)
    again = client.post("/api/survey/start", json={"bill_id": bill_id}, headers=h).json()
    assert again["id"] == row["id"] and again["provider_name"] == "Sample Hospital"
    assert client.post("/api/survey/start", json={"bill_id": bill_id}, headers=other).status_code == 404
    assert client.post("/api/survey/start", json={"bill_id": 999999}, headers=h).status_code == 404
    assert client.post("/api/survey/follow-up", json={"survey_id": row["id"], "provider_outcome": "waiting"},
                       headers=other).status_code == 404


def test_validation(client):
    h, _ = signup(client)
    bill_id, flags, row = reach_survey(client, h)
    assert submit(client, h, survey_id=row["id"], provider_outcome="maybe").status_code == 422
    assert submit(client, h, survey_id=row["id"], amount_saved=-5).status_code == 422
    assert submit(client, h, survey_id=row["id"], amount_saved="12.345").status_code == 422
    assert submit(client, h, survey_id=row["id"], ui_language="<script>").status_code == 422
    assert submit(client, h, survey_id=row["id"], satisfaction=6).status_code == 422
    r = submit(client, h, survey_id=row["id"], provider_outcome="fixed", flags_confirmed=flags + 1)
    assert r.status_code == 422 and "flagged" in r.json()["detail"]
    r = submit(client, h, survey_id=row["id"], flags_accurate=flags + 1)
    assert r.status_code == 422
    assert client.post("/api/survey/follow-up", json={"provider_outcome": "fixed"}).status_code == 401


def test_amount_only_counts_when_fixed(client):
    h, _ = signup(client)
    _, _, row = reach_survey(client, h)
    r = submit(client, h, survey_id=row["id"], provider_outcome="charges_right", amount_saved="300.00",
               flags_confirmed=2)
    assert r.status_code == 200
    assert Decimal(r.json()["amount_saved"]) == 0 and r.json()["flags_confirmed"] == 0
    assert r.json()["status"] == "completed"


def test_update_waiting_then_completed_is_final(client):
    h, _ = signup(client)
    other, _ = signup(client)
    _, flags, row = reach_survey(client, h)
    sid = row["id"]
    assert client.patch(f"/api/survey/{sid}", json={"provider_outcome": "fixed"}, headers=h).status_code == 409
    submit(client, h, survey_id=sid, provider_outcome="waiting")
    assert client.patch(f"/api/survey/{sid}", json={"provider_outcome": "fixed"}, headers=other).status_code == 404
    r = client.patch(f"/api/survey/{sid}", json={"provider_outcome": "fixed", "amount_saved": "240.00",
                                                  "flags_confirmed": flags}, headers=h)
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["status"] == "completed" and Decimal(out["amount_saved"]) == Decimal("240.00")
    assert out["helped_understand"] is True          # earlier answers are kept
    assert client.patch(f"/api/survey/{sid}", json={"provider_outcome": "waiting"}, headers=h).status_code == 409
    assert submit(client, h, survey_id=sid).status_code == 409

    mine = client.get("/api/survey/mine", headers=h).json()
    assert mine["latest"]["id"] == sid and len(mine["responses"]) == 1


def test_follow_up_without_a_check_creates_a_row(client):
    h, _ = signup(client)
    r = client.post("/api/survey/follow-up", json={"provider_outcome": "fixed", "amount_saved": "50"}, headers=h)
    assert r.status_code == 200 and r.json()["status"] == "completed"
    assert r.json()["flags_found"] == 0 and r.json()["check_date"]


# ---------- public numbers ----------
def test_public_stats_follow_the_rules(client):
    s = client.get("/api/stats/public").json()          # no login needed
    assert s["total_responses"] == 0 and s["accuracy_rate"] is None and s["early_results"] is True
    assert s["accuracy_goal"] == 0.95

    a, _ = signup(client)
    _, flags_a, ra = reach_survey(client, a)
    submit(client, a, survey_id=ra["id"], provider_outcome="fixed", amount_saved="240", flags_confirmed=flags_a,
           flags_accurate=flags_a)
    b, _ = signup(client)
    _, flags_b, rb = reach_survey(client, b)
    submit(client, b, survey_id=rb["id"], provider_outcome="charges_right", helped_understand=False,
           english_first_language=False, ui_language="es", flags_inaccurate=1)
    c, _ = signup(client)
    _, _, rc = reach_survey(client, c)
    submit(client, c, survey_id=rc["id"], provider_outcome="waiting", english_first_language=False, ui_language="ar")
    d, _ = signup(client)
    reach_survey(client, d)                              # reached the survey, didn't submit: not counted

    s = client.get("/api/stats/public").json()
    assert s["total_responses"] == 3 and s["completed_responses"] == 2
    assert s["accuracy_flags_found"] == flags_a + flags_b
    assert s["accuracy_rate"] == round(flags_a / (flags_a + flags_b), 4)
    assert s["error_rate"] == round(1 - s["accuracy_rate"], 4)
    assert s["helped_rate"] == round(2 / 3, 4)           # "didn't help" still counts
    assert s["saved_rate"] == 0.5
    assert Decimal(s["total_dollars_saved"]) == Decimal("240.00")
    assert Decimal(s["average_saved"]) == Decimal("240.00")
    assert s["non_native_english_assisted"] == 2 and s["non_native_by_language"] == {"ar": 1, "es": 1}
    assert s["patient_rated_flags"] == flags_a + 1
    assert s["early_results"] is True and s["last_updated"]


def test_stats_are_cached_but_a_new_survey_refreshes_them(client, monkeypatch):
    monkeypatch.setattr(settings, "STATS_CACHE_SECONDS", 3600)
    assert client.get("/api/stats/public").json()["total_responses"] == 0
    u, _ = signup(client)
    user_id = client.get("/api/me", headers=u).json()["id"]
    with SessionLocal() as db:                           # a change that skips the API: cache still serves 0
        db.add(SurveyResponse(user_id=user_id, status="waiting", provider_outcome="waiting", flags_found=0,
                              amount_saved=Decimal("0")))
        db.commit()
    assert client.get("/api/stats/public").json()["total_responses"] == 0
    h, _ = signup(client)
    _, _, row = reach_survey(client, h)
    submit(client, h, survey_id=row["id"])
    assert client.get("/api/stats/public").json()["total_responses"] == 2


# ---------- reminders ----------
@pytest.fixture
def outbox(monkeypatch):
    sent = []
    monkeypatch.setattr(settings, "EMAIL_API_KEY", "xkeysib-test")
    monkeypatch.setattr(settings, "EMAIL_FROM_ADDRESS", "hello@candorify.test")

    def fake_send(to, name, subject, body_html, body_text):
        sent.append({"to": to, "subject": subject, "html": body_html, "text": body_text})
        return True
    monkeypatch.setattr(email_mod, "send_email", fake_send)
    return sent


def age(survey_id, days):
    """Moves a survey's submit time (and last reminder) back by `days`."""
    with SessionLocal() as db:
        r = db.get(SurveyResponse, survey_id)
        r.submitted_at = svc.utcnow() - timedelta(days=days)
        if r.last_reminder_at:
            r.last_reminder_at = svc.utcnow() - timedelta(days=days)
        db.commit()


def cron(client, secret=CRON):
    return client.post("/api/internal/send-reminders", headers={"X-Cron-Secret": secret} if secret else {})


def test_reminder_endpoint_needs_the_secret(client, outbox, monkeypatch):
    assert cron(client, secret=None).status_code == 401
    assert cron(client, secret="wrong").status_code == 401
    monkeypatch.setattr(settings, "INTERNAL_CRON_SECRET", None)
    assert cron(client).status_code == 503


def test_reminders_every_7_days_max_3_and_stop_when_completed(client, outbox):
    h, email = signup(client, name="Jordan Ellis")
    _, _, row = reach_survey(client, h)
    sid = row["id"]
    submit(client, h, survey_id=sid, provider_outcome="not_contacted")
    assert cron(client).json()["sent"] == 0              # not 7 days yet
    for n in range(1, 4):
        age(sid, 7)
        r = cron(client).json()
        assert r["sent"] == 1, r
        assert cron(client).json()["sent"] == 0          # same day: nothing more
    age(sid, 30)
    assert cron(client).json()["sent"] == 0              # max 3
    assert len(outbox) == 3 and outbox[0]["to"] == email
    assert outbox[0]["subject"] == "Did your provider get back to you, Jordan?"
    assert "Hi Jordan," in outbox[0]["text"] and "Unsubscribe" in outbox[0]["html"]
    assert "profile.html#surveys" in outbox[0]["text"]

    h2, _ = signup(client)
    _, _, row2 = reach_survey(client, h2)
    submit(client, h2, survey_id=row2["id"], provider_outcome="waiting")
    client.patch(f"/api/survey/{row2['id']}", json={"provider_outcome": "charges_right"}, headers=h2)
    age(row2["id"], 8)
    assert cron(client).json()["due"] == 0               # completed: no reminder


def test_reminder_name_falls_back_and_unsubscribe_stops_them(client, outbox):
    h, _ = signup(client)
    _, _, row = reach_survey(client, h)
    submit(client, h, survey_id=row["id"], provider_outcome="waiting")
    age(row["id"], 7)
    cron(client)
    assert outbox[-1]["subject"] == "Did your provider get back to you, there?"
    link = [w for w in outbox[-1]["text"].split() if "unsubscribe=" in w][0]
    token = link.split("unsubscribe=")[1]
    assert client.get("/api/me", headers={"Authorization": "Bearer " + token}).status_code == 401   # not a login
    assert client.post("/api/survey/unsubscribe", json={"token": "x" * 20}).status_code == 400
    assert client.post("/api/survey/unsubscribe", json={"token": token}).status_code == 204
    assert client.get("/api/survey/mine", headers=h).json()["reminders_opt_out"] is True
    age(row["id"], 7)
    assert cron(client).json()["due"] == 0


def test_no_email_key_means_nothing_sent(client, monkeypatch):
    monkeypatch.setattr(settings, "EMAIL_API_KEY", None)
    h, _ = signup(client)
    _, _, row = reach_survey(client, h)
    submit(client, h, survey_id=row["id"], provider_outcome="waiting")
    age(row["id"], 7)
    r = cron(client).json()
    assert r["sent"] == 0 and r["due"] == 1 and r["skipped_reason"]


def test_one_email_per_user_for_several_open_checks(client, outbox):
    h, _ = signup(client)
    _, _, r1 = reach_survey(client, h)
    submit(client, h, survey_id=r1["id"], provider_outcome="waiting")
    _, _, r2 = reach_survey(client, h, provider="Other Clinic")
    submit(client, h, survey_id=r2["id"], provider_outcome="not_contacted")
    age(r1["id"], 7)
    age(r2["id"], 7)
    assert cron(client).json()["sent"] == 1 and len(outbox) == 1
    rows = client.get("/api/survey/mine", headers=h).json()["responses"]
    assert [r["reminder_count"] for r in rows] == [1, 1]
    assert [r["provider_name"] for r in rows] == ["Other Clinic", "Sample Hospital"]


# ---------- privacy ----------
def test_bill_expiry_keeps_surveys_and_account_deletion_removes_them(client):
    from app.services.retention import sweep_expired_bills
    h, _ = signup(client)
    bill_id, _, row = reach_survey(client, h)
    with SessionLocal() as db:
        db.get(BillRecord, bill_id).created_at = svc.utcnow() - timedelta(days=settings.RETENTION_DAYS + 1)
        db.commit()
        sweep_expired_bills(db)
        assert db.get(BillRecord, bill_id) is None
        assert db.get(SurveyResponse, row["id"]) is not None     # the survey stays
    assert client.delete("/api/me", headers=h).status_code == 204
    with SessionLocal() as db:
        assert db.get(SurveyResponse, row["id"]) is None


def test_survey_row_has_no_bill_contents():
    cols = set(SurveyResponse.__table__.columns.keys())
    assert not cols & {"lines", "code", "description", "line_total", "stated_subtotal", "payments", "file"}


def test_purpose_token_is_never_a_login(client):
    token = create_purpose_token(1, "unsubscribe", timedelta(days=1))
    assert client.get("/api/me", headers={"Authorization": "Bearer " + token}).status_code == 401