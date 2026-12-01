"""Compare to Medicare (Premium): each charge next to Medicare's national price for the same code.

Prices come from data/medicare_prices.csv, built from CMS's official files by scripts/build_medicare_prices.py
(Physician Fee Schedule and Clinical Lab Fee Schedule). Hospital revenue codes (e.g. 0120 room and board),
most drugs (J codes, paid from a different list) and codes Medicare doesn't price show as "Not listed".
A big gap is a reason to ask questions, not proof of an error: Medicare pays less than most other payers.
"""
import csv
import re
from decimal import ROUND_HALF_UP, Decimal
from functools import lru_cache
from pathlib import Path

from pydantic import BaseModel

PRICES = Path(__file__).resolve().parents[2] / "data" / "medicare_prices.csv"
_CODE = re.compile(r"[A-Z0-9]{5}")
SCHEDULES = {"PFS": "Medicare Physician Fee Schedule", "CLFS": "Medicare Clinical Lab Fee Schedule"}

DISCLAIMER = ("Medicare's 2026 national price for the same code, from CMS's official fee schedules. "
              "Hospitals usually charge more than Medicare pays, so a higher price isn't automatically an error, "
              "but a charge many times higher is worth asking about. Hospital room, supply and most drug codes "
              "aren't on these lists and show as \"Not listed\". This is information, not legal or medical advice.")


class MedicareLine(BaseModel):
    line_no: int
    code: str
    description: str
    quantity: Decimal
    charged_unit_price: Decimal
    medicare_rate: Decimal | None      # None: Medicare doesn't list this code
    ratio: Decimal | None              # charged / Medicare, e.g. 6.2 (times more)
    schedule: str | None = None


class MedicareComparison(BaseModel):
    bill_id: int
    lines: list[MedicareLine]
    listed: int                        # lines with a Medicare price
    disclaimer: str = DISCLAIMER
    source: str


@lru_cache(maxsize=1)
def _table() -> tuple[dict[str, tuple[Decimal, str]], str]:
    prices: dict[str, tuple[Decimal, str]] = {}
    source = ""
    with open(PRICES, encoding="utf-8", newline="") as f:
        first = f.readline()
        if first.startswith("#"):
            source = first.lstrip("# ").strip()
        else:
            f.seek(0)
        for row in csv.DictReader(f):
            prices[row["code"].strip().upper()] = (Decimal(row["medicare_price"]), row["schedule"].strip())
    return prices, source


def normalize_code(code: str) -> str:
    """'71046-26', ' 71046 ', '71046 TC' -> '71046'. Anything else is returned upper-cased."""
    text = (code or "").strip().upper()
    m = _CODE.match(text)
    return m.group(0) if m else text


def price_for(code: str) -> tuple[Decimal, str] | None:
    return _table()[0].get(normalize_code(code))


def compare(bill) -> MedicareComparison:
    """`bill` is a stored BillRecord (lines with line_no, code, description, quantity, unit_price, line_total)."""
    out: list[MedicareLine] = []
    for ln in bill.lines:
        qty = Decimal(ln.quantity or 0)
        unit = Decimal(ln.unit_price or 0)
        if unit <= 0 and qty > 0 and Decimal(ln.line_total or 0) > 0:
            unit = (Decimal(ln.line_total) / qty).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        hit = price_for(ln.code)
        rate, schedule = (hit if hit else (None, None))
        ratio = None
        if rate and rate > 0 and unit > 0:
            ratio = (unit / rate).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
        out.append(MedicareLine(line_no=ln.line_no, code=ln.code, description=ln.description, quantity=qty,
                                charged_unit_price=unit, medicare_rate=rate, ratio=ratio,
                                schedule=SCHEDULES.get(schedule) if schedule else None))
    return MedicareComparison(bill_id=bill.id, lines=out, listed=sum(1 for l in out if l.medicare_rate is not None),
                              source=_table()[1])