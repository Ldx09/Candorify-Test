"""Request/response shapes for the survey, the public results numbers and reminder emails."""
from datetime import date, datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator

Outcome = Literal["fixed", "charges_right", "waiting", "not_contacted"]
Money = Decimal
MONEY = dict(ge=0, le=Decimal("10000000"), max_digits=12, decimal_places=2)


def _language(v: str | None) -> str | None:
    if v is None or v == "":
        return None
    v = v.strip().lower()
    if not (2 <= len(v) <= 10) or not all(c.isalnum() or c == "-" for c in v):
        raise ValueError("must be a language code like en or es")
    return v


class SurveyStart(BaseModel):
    """Sent when the user reaches the survey step of a check."""
    bill_id: int = Field(gt=0)
    provider_name: str | None = Field(default=None, max_length=200)
    flags_found: int | None = Field(default=None, ge=0, le=500)   # how many flags the user saw (default: the bill's)

    @field_validator("provider_name")
    @classmethod
    def _name(cls, v: str | None) -> str | None:
        v = " ".join((v or "").split())
        return v or None


class _Answers(BaseModel):
    provider_outcome: Outcome
    amount_saved: Money = Field(default=Decimal("0"), **MONEY)
    flags_confirmed: int | None = Field(default=None, ge=0, le=500)
    helped_understand: bool | None = None
    english_first_language: bool | None = None
    ui_language: str | None = Field(default=None, max_length=10)

    @field_validator("ui_language")
    @classmethod
    def _lang(cls, v: str | None) -> str | None:
        return _language(v)

    @model_validator(mode="after")
    def _only_when_fixed(self):
        # Only "They fixed some or all of it" saves money and confirms flags.
        if self.provider_outcome != "fixed":
            self.amount_saved = Decimal("0")
            self.flags_confirmed = 0 if self.provider_outcome == "charges_right" else None
        return self


class SurveyIn(_Answers):
    """POST /api/survey/follow-up: the end-of-check survey, or a follow-up later on."""
    survey_id: int | None = Field(default=None, gt=0)
    bill_id: int | None = Field(default=None, gt=0)
    flags_found: int | None = Field(default=None, ge=0, le=500)   # how many flags the user saw (first submit only)
    flags_accurate: int = Field(default=0, ge=0, le=500)
    flags_inaccurate: int = Field(default=0, ge=0, le=500)
    flags_unsure: int = Field(default=0, ge=0, le=500)
    missed_errors: Literal["yes", "no", "unsure"] | None = None
    helped: Literal["yes", "somewhat", "no"] | None = None
    satisfaction: int | None = Field(default=None, ge=1, le=5)
    estimated_savings: Money | None = Field(default=None, **MONEY)


class SurveyUpdate(_Answers):
    """PATCH /api/survey/{id}: update a "waiting" or "not contacted" answer once the provider replies."""


class SurveyOut(BaseModel):
    id: int
    status: str
    provider_name: str | None
    check_date: date | None
    provider_outcome: str | None
    amount_saved: Decimal
    helped_understand: bool | None
    english_first_language: bool | None
    ui_language: str | None
    flags_found: int
    flags_confirmed: int | None
    reminder_count: int
    last_reminder_at: datetime | None
    created_at: datetime | None
    updated_at: datetime | None
    submitted_at: datetime | None

    model_config = {"from_attributes": True}

    @field_validator("amount_saved", mode="before")
    @classmethod
    def _zero(cls, v):
        return v if v is not None else Decimal("0")

    @field_validator("flags_found", "reminder_count", mode="before")
    @classmethod
    def _int(cls, v):
        return v or 0


class SurveyMine(BaseModel):
    """GET /api/survey/mine: what the dashboard and the survey lock need."""
    survey_required: bool              # True: a finished check has no survey yet, so the app is locked
    required: SurveyOut | None         # the check whose survey is needed (oldest first)
    latest: SurveyOut | None           # the latest submitted answer
    responses: list[SurveyOut]         # every check, newest first
    reminders_opt_out: bool


class UnsubscribeIn(BaseModel):
    token: str = Field(min_length=10, max_length=1000)


class PublicStats(BaseModel):
    total_responses: int
    completed_responses: int
    accuracy_rate: float | None          # provider-confirmed; None until a completed answer has flags
    accuracy_goal: float
    error_rate: float | None
    accuracy_flags_found: int            # the denominator behind accuracy_rate
    accuracy_flags_confirmed: int
    patient_rated_accuracy: float | None # from step 6: flags patients rated accurate / (accurate + not accurate)
    patient_rated_flags: int
    helped_rate: float | None
    helped_answers: int
    saved_rate: float | None
    total_dollars_saved: Decimal
    average_saved: Decimal | None
    responses_with_savings: int
    non_native_english_assisted: int
    non_native_by_language: dict[str, int]
    early_results: bool                  # fewer than EARLY_RESULTS_MIN completed answers
    early_results_min: int
    last_updated: datetime


class ReminderRun(BaseModel):
    due: int            # users with at least one reminder due
    sent: int
    failed: int
    skipped_reason: str | None = None
    
    


class LabTest(BaseModel):
    """GET /api/stats/lab-test: the check engine scored on freshly made-up bills with planted mistakes."""
    bills_evaluated: int
    mistakes_planted: int
    true_positives: int          # planted mistakes the engine caught
    false_negatives: int         # planted mistakes it missed
    false_positives: int         # flags that weren't a planted mistake
    clean_bills: int
    clean_bills_flagged: int
    recall: float                # share of planted mistakes caught
    precision: float             # share of flags that were real mistakes
    false_positive_rate: float   # share of clean bills that got any flag
    recall_goal: float
    false_alarm_limit: float
    meets_target: bool