"""Builds data/medicare_prices.csv (used by "Compare to Medicare") from CMS's official files.

Download from cms.gov (they are not kept in this repo):
  1. PFS Relative Value File, e.g. RVU26D.zip
     https://www.cms.gov/medicare/payment/fee-schedules/physician/pfs-relative-value-files
  2. Clinical Laboratory Fee Schedule, e.g. clfs_cy2026_q4v1.zip
     https://www.cms.gov/medicare/payment/fee-schedules/clinical-laboratory-fee-schedule-clfs/files

Run from the backend folder (the zips can stay zipped):
    python -m scripts.build_medicare_prices --rvu path/to/RVU26D.zip --clfs path/to/clfs_cy2026_q4v1.zip
    (add --all to keep every code instead of only the codes Candorify knows)

How each price is worked out (national amounts, no geographic adjustment):
  - Physician Fee Schedule (doctor and procedure codes): total RVUs x the conversion factor, both from the
    PPRRVU file. The non-facility total is used (Medicare's full price for the service); when CMS marks the
    non-facility price "NA" the facility total is used. Only payable codes (status A, R, T) with a price.
  - Clinical Lab Fee Schedule (lab tests): the national limit amount (RATE), plain code without a modifier.
  - A code on both lists uses the lab price (Medicare pays lab tests from the lab schedule).
Only codes and prices are written. CPT descriptions are copyrighted by the AMA, so none are copied.
"""
import argparse
import csv
import io
import json
import sys
import zipfile
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from pathlib import Path

DATA = Path(__file__).resolve().parent.parent / "data"
OUT = DATA / "medicare_prices.csv"
PAYABLE = {"A", "R", "T"}
CENT = Decimal("0.01")


def _read_text(path: Path, name_has: str, suffix: str = ".csv") -> tuple[str, str]:
    """(file name, text) of the CSV inside a zip, or of the CSV itself."""
    if path.suffix.lower() == ".zip":
        with zipfile.ZipFile(path) as z:
            names = [n for n in z.namelist() if name_has.lower() in n.lower() and n.lower().endswith(suffix)]
            if not names:
                raise SystemExit(f"No {name_has}*{suffix} file inside {path.name}")
            names.sort()
            return names[-1], z.read(names[-1]).decode("latin-1")
    return path.name, path.read_text(encoding="latin-1")


def _dec(text: str) -> Decimal | None:
    try:
        return Decimal(text.strip())
    except (InvalidOperation, AttributeError):
        return None


def pfs_prices(path: Path) -> tuple[dict[str, Decimal], str]:
    name, text = _read_text(path, "PPRRVU")
    rows = list(csv.reader(io.StringIO(text)))
    head = next((i for i, r in enumerate(rows) if r and r[0].strip().upper() == "HCPCS"), None)
    if head is None:
        raise SystemExit(f"{name}: no header row starting with HCPCS")
    cols = [c.strip().upper() for c in rows[head]]
    # Two columns are both called "TOTAL" (non-facility, then facility) and two "INDICATOR" (NA flags).
    totals = [i for i, c in enumerate(cols) if c == "TOTAL"]
    na_flags = [i for i, c in enumerate(cols) if c == "INDICATOR"]
    need = {"MOD": cols.index("MOD"), "CODE": cols.index("CODE"), "FACTOR": cols.index("FACTOR")}
    if len(totals) < 2 or len(na_flags) < 2:
        raise SystemExit(f"{name}: unexpected column layout")
    nonfac_total, fac_total = totals[0], totals[1]
    nonfac_na = na_flags[0]
    prices: dict[str, Decimal] = {}
    for r in rows[head + 1:]:
        if len(r) <= max(fac_total, need["FACTOR"]) or not r[0].strip():
            continue
        code, mod, status = r[0].strip().upper(), r[need["MOD"]].strip(), r[need["CODE"]].strip().upper()
        if mod or status not in PAYABLE:
            continue
        factor = _dec(r[need["FACTOR"]])
        total = _dec(r[fac_total] if r[nonfac_na].strip().upper() == "NA" else r[nonfac_total])
        if not factor or not total or total <= 0:
            continue
        prices[code] = (total * factor).quantize(CENT, rounding=ROUND_HALF_UP)
    return prices, name


def lab_prices(path: Path) -> tuple[dict[str, Decimal], str]:
    name, text = _read_text(path, "CLFS")
    rows = list(csv.reader(io.StringIO(text)))
    head = next((i for i, r in enumerate(rows) if r and r[0].strip().upper() == "YEAR"), None)
    if head is None:
        raise SystemExit(f"{name}: no header row starting with YEAR")
    cols = [c.strip().upper() for c in rows[head]]
    hcpcs, mod, rate = cols.index("HCPCS"), cols.index("MOD"), cols.index("RATE")
    prices: dict[str, Decimal] = {}
    for r in rows[head + 1:]:
        if len(r) <= rate or r[mod].strip():
            continue
        value = _dec(r[rate])
        if value and value > 0:
            prices[r[hcpcs].strip().upper()] = value.quantize(CENT, rounding=ROUND_HALF_UP)
    return prices, name


def known_codes() -> set[str]:
    """Every code Candorify has a description for (the bills people upload mostly use these)."""
    codes: set[str] = set()
    for f in ("cpt_codes.json", "medical_codes.json"):
        codes.update(k.strip().upper() for k in json.loads((DATA / f).read_text(encoding="utf-8")))
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from scripts.generate_bills import CATALOG
    codes.update(c for c, *_ in CATALOG)
    return codes


def main() -> int:
    p = argparse.ArgumentParser(description="Build data/medicare_prices.csv from CMS files.")
    p.add_argument("--rvu", type=Path, required=True, help="RVUyyX.zip or the PPRRVU*.csv inside it")
    p.add_argument("--clfs", type=Path, required=True, help="the CLFS zip or the PUF_CLFS*.csv inside it")
    p.add_argument("--all", action="store_true", help="keep every code, not only codes Candorify knows")
    p.add_argument("--out", type=Path, default=OUT)
    args = p.parse_args()

    pfs, pfs_name = pfs_prices(args.rvu)
    lab, lab_name = lab_prices(args.clfs)
    merged = {code: (price, "PFS") for code, price in pfs.items()}
    merged.update({code: (price, "CLFS") for code, price in lab.items()})
    if not args.all:
        keep = known_codes()
        merged = {c: v for c, v in merged.items() if c in keep}

    args.out.parent.mkdir(parents=True, exist_ok=True)
    with open(args.out, "w", newline="", encoding="utf-8") as f:
        f.write(f"# Medicare national prices. Sources: {Path(pfs_name).name} (Physician Fee Schedule), "
                f"{Path(lab_name).name} (Clinical Lab Fee Schedule). Built by scripts/build_medicare_prices.py\n")
        w = csv.writer(f)
        w.writerow(["code", "medicare_price", "schedule"])
        for code in sorted(merged):
            price, schedule = merged[code]
            w.writerow([code, f"{price:.2f}", schedule])
    print(f"PFS: {len(pfs)} priced codes from {pfs_name}")
    print(f"CLFS: {len(lab)} priced codes from {lab_name}")
    print(f"Wrote {len(merged)} codes -> {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())