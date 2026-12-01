from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator

from app.letters.generate import LetterDetails
from app.schemas.translation import check_language


class FlagSelector(BaseModel):
    rule: Literal["duplicate_line", "line_math", "subtotal_mismatch", "answer_mismatch", "payment_mismatch", "overpaid",
                  "eob_owe_mismatch", "eob_paid_mismatch", "eob_billed_mismatch"]
    line_no: int | None = None  # None for the subtotal flag


class LetterItem(BaseModel):
    """A charge the patient typed in themselves (Letters page), or one the website flagged on its own."""
    code: str = Field(default="", max_length=20)
    description: str = Field(default="", max_length=200)
    note: str = Field(default="", max_length=500)

    @field_validator("code", "description", "note")
    @classmethod
    def _strip(cls, v: str) -> str:
        return " ".join(v.split())


class LetterRequest(LetterDetails):
    """Body for POST /api/letters. Patient/provider details are optional: blanks become [placeholders].
    bill_id is optional: the Letters page writes letters without an uploaded bill."""
    bill_id: int | None = None
    letter_type: Literal["request", "dispute"]
    # Dispute only. Which flags go in the letter, in order of preference:
    #   flag_ids -> exactly these flags;  flags -> by rule + line;
    #   neither  -> flags with status "add_to_letter", or if none are marked, every flag not "dismissed".
    flag_ids: list[int] = Field(default_factory=list)
    flags: list[FlagSelector] = Field(default_factory=list)
    # Dispute only: extra charges to ask about, listed after the flags (typed in, or flagged by the website).
    items: list[LetterItem] = Field(default_factory=list, max_length=30)
    # Premium: Gemini rewrites the letter in a personal voice. Every number, code and date is checked afterwards.
    rewrite: bool = False
    # Optional: also return a read-only copy in this language. The letter itself is always English.
    language: str | None = Field(default=None, max_length=10)

    _lang = field_validator("language")(check_language)

    @model_validator(mode="after")
    def _flags_only_for_dispute(self):
        if (self.flags or self.flag_ids or self.items) and self.letter_type != "dispute":
            raise ValueError("flags and items can only be sent with letter_type 'dispute'")
        if (self.flags or self.flag_ids) and self.bill_id is None:
            raise ValueError("flags need a bill_id")
        self.items = [i for i in self.items if i.code or i.description]
        if self.letter_type == "dispute" and self.bill_id is None and not self.items:
            raise ValueError("Add at least one charge to ask about")
        return self


class LetterOut(BaseModel):
    letter_type: Literal["request", "dispute"]
    bill_id: int | None = None
    text: str
    flag_count: int = 0
    flagged_lines: list[int] = Field(default_factory=list)  # bill lines the dispute letter questions
    flag_ids: list[int] = Field(default_factory=list)       # the flags included in the letter
    translation: "LetterTranslation | None" = None          # read-only copy, only if `language` was sent
    rewritten: bool = False   # True: the personal (Gemini) version; False: the standard wording
    note: str = ""            # why the standard wording was kept, when a rewrite was asked for


class LetterTranslation(BaseModel):
    language: str
    language_name: str
    rtl: bool
    text: str          # the letter in the user's language (or English if translation wasn't possible)
    translated: bool
    note: str          # "The English version is the official one" etc.


LetterOut.model_rebuild()