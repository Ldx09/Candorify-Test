"""Table `survey_responses`: the survey at the end of a bill check, and its later updates.

Privacy: a row holds only the user's survey answers and two labels for their dashboard (the provider's name
and the date of the check). It never holds bill contents: no charges, codes, amounts from the bill or files.
Rows belong to the user (deleted with the account) and are NOT deleted when the bill itself expires.

Status:
    needed         the user reached the survey step but hasn't submitted it yet (the app is locked)
    waiting        submitted: "Still waiting" on the provider (reminder emails)
    not_contacted  submitted: "I didn't contact them" (reminder emails)
    completed      submitted: "They fixed some or all of it" or "They said the charges were right"
"""
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import Boolean, Date, DateTime, ForeignKey, Integer, Numeric, String, func
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base

OUTCOMES = ("fixed", "charges_right", "waiting", "not_contacted")
COMPLETED_OUTCOMES = ("fixed", "charges_right")
OPEN_STATUSES = ("waiting", "not_contacted")     # submitted, but the provider hasn't settled it yet


def status_for(outcome: str | None) -> str:
    if outcome is None:
        return "needed"
    return "completed" if outcome in COMPLETED_OUTCOMES else outcome


class SurveyResponse(Base):
    __tablename__ = "survey_responses"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(),
                                                 onupdate=func.now())
    submitted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    # Which check this is about. bill_id is only a number to find the row while the bill exists (no link to
    # the bill's contents); the bill itself is deleted when the survey is submitted.
    bill_id: Mapped[int | None] = mapped_column(Integer, index=True)
    provider_name: Mapped[str | None] = mapped_column(String(200))
    check_date: Mapped[date | None] = mapped_column(Date)

    status: Mapped[str] = mapped_column(String(20), default="needed", index=True)
    provider_outcome: Mapped[str | None] = mapped_column(String(20))      # one of OUTCOMES
    amount_saved: Mapped[Decimal] = mapped_column(Numeric(12, 2), default=Decimal("0"))
    helped_understand: Mapped[bool | None] = mapped_column(Boolean)
    english_first_language: Mapped[bool | None] = mapped_column(Boolean)
    ui_language: Mapped[str | None] = mapped_column(String(10))
    flags_found: Mapped[int] = mapped_column(Integer, default=0)
    flags_confirmed: Mapped[int | None] = mapped_column(Integer)

    # The rest of the end-of-check survey (the patient's own judgment, shown apart from provider-confirmed numbers)
    flags_accurate: Mapped[int] = mapped_column(Integer, default=0)
    flags_inaccurate: Mapped[int] = mapped_column(Integer, default=0)
    flags_unsure: Mapped[int] = mapped_column(Integer, default=0)
    missed_errors: Mapped[str | None] = mapped_column(String(10))          # yes | no | unsure
    helped: Mapped[str | None] = mapped_column(String(10))                 # yes | somewhat | no
    satisfaction: Mapped[int | None] = mapped_column(Integer)              # 1 to 5
    estimated_savings: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))

    reminder_count: Mapped[int] = mapped_column(Integer, default=0)
    last_reminder_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))