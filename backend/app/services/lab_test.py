"""The "Lab test" on the results page: runs the check engine on freshly made-up bills with known,
planted mistakes and reports how many it caught and how many false alarms it raised.

Every run makes new bills (a new random seed), using the same generator as scripts/generate_bills.py.
Nothing is stored and no real bill is used. Results are cached briefly so the public button can't be
used to keep the server busy.
"""
import random
import threading
import time
from decimal import Decimal

from app.engine.checks import run_checks
from app.models.bill import Bill
from app.models.line_item import LineItem
from scripts.generate_bills import DEFECT_TYPES, generate_bill

BILLS = 100
CACHE_SECONDS = 30
RECALL_GOAL = 0.95          # catch at least 95% of the planted mistakes
FALSE_ALARM_LIMIT = 0.05    # and flag fewer than 5% of the clean bills

# The rules the engine should fire for each kind of planted mistake.
EXPECTED_RULES = {
    "none": set(),
    "duplicate": {"duplicate_line"},
    "line_math": {"line_math"},
    "subtotal": {"subtotal_mismatch"},
    "mixed": {"duplicate_line", "line_math"},
}

_lock = threading.Lock()
_cache: tuple[float, dict] | None = None


def _to_bill(bill_id: str, lines: list[dict], stated_subtotal: Decimal) -> Bill:
    return Bill(bill_id=bill_id, stated_subtotal=stated_subtotal, lines=[
        LineItem(line_no=ln["line_no"], code=ln["code"], description=ln["description"],
                 quantity=Decimal(ln["quantity"]), unit_price=ln["unit_price"], line_total=ln["line_total"])
        for ln in lines])


def run(count: int = BILLS, seed: int | None = None) -> dict:
    """Makes `count` bills (an even mix of clean bills and each kind of mistake) and scores the engine."""
    rng = random.Random(seed if seed is not None else random.SystemRandom().randrange(1, 2**31))
    defects = [DEFECT_TYPES[i % len(DEFECT_TYPES)] for i in range(count)]
    rng.shuffle(defects)

    caught = missed = real_flags = false_flags = clean = clean_flagged = 0
    for n, defect in enumerate(defects, start=1):
        lines, subtotal, _key = generate_bill(rng, f"LAB-{n:03d}", defect, vary_wording=True)
        report = run_checks(_to_bill(f"LAB-{n:03d}", lines, subtotal))
        expected = EXPECTED_RULES[defect]
        fired = {f.rule for f in report.flags}

        caught += len(expected & fired)
        missed += len(expected - fired)
        for f in report.flags:
            if f.rule in expected:
                real_flags += 1
            else:
                false_flags += 1
        if defect == "none":
            clean += 1
            clean_flagged += bool(report.flags)

    planted = caught + missed
    recall = caught / planted if planted else 1.0
    precision = real_flags / (real_flags + false_flags) if (real_flags + false_flags) else 1.0
    false_alarm_rate = clean_flagged / clean if clean else 0.0
    return {
        "bills_evaluated": count,
        "mistakes_planted": planted,
        "true_positives": caught,
        "false_negatives": missed,
        "false_positives": false_flags,
        "clean_bills": clean,
        "clean_bills_flagged": clean_flagged,
        "recall": round(recall, 4),
        "precision": round(precision, 4),
        "false_positive_rate": round(false_alarm_rate, 4),
        "recall_goal": RECALL_GOAL,
        "false_alarm_limit": FALSE_ALARM_LIMIT,
        "meets_target": recall >= RECALL_GOAL and false_alarm_rate < FALSE_ALARM_LIMIT,
    }


def cached_run() -> dict:
    """The latest result if it is under CACHE_SECONDS old, otherwise a fresh run."""
    global _cache
    with _lock:
        now = time.monotonic()
        if _cache is None or now - _cache[0] > CACHE_SECONDS:
            _cache = (now, run())
        return _cache[1]


def clear_cache() -> None:
    global _cache
    with _lock:
        _cache = None