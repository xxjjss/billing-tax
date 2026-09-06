#!/usr/bin/env python3
"""Ingest a raw bill and normalize it into structured JSON.

Input:  a bill file. Currently supports CSV exports (date, description,
        amount columns) or a UTF-8 text dump of the bill.
Output: out/bills/<vendor>_<date>.json — a normalized bill record that the
        tax-classification skill/classify.py can consume.

Usage:
    python3 scripts/ingest_bill.py <bill.csv> [--vendor "Vendor Name"]
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import sys
from datetime import datetime
from pathlib import Path

AMOUNT_RE = re.compile(r"[-+]?[0-9][0-9,]*(?:\.[0-9]{2})?")
OUTPUT_DIR = Path(__file__).resolve().parent.parent / "out" / "bills"


def parse_amount(raw: str) -> str:
    """Return a canonical decimal string, or raise on garbage."""
    match = AMOUNT_RE.search(raw.strip().replace(",", ""))
    if not match:
        raise ValueError(f"could not parse amount from {raw!r}")
    return match.group(0)


def read_csv(path: Path, vendor: str | None) -> dict:
    with path.open(newline="", encoding="utf-8-sig") as fh:
        rows = list(csv.DictReader(fh))
    if not rows:
        raise ValueError("CSV has no data rows")

    date_field = next((k for k in rows[0] if re.search(r"date", k, re.I)), None)
    desc_field = next((k for k in rows[0] if re.search(r"desc|name|item", k, re.I)), None)
    if date_field is None or desc_field is None:
        raise ValueError("CSV needs 'date' and description columns")

    amount_field = next((k for k in rows[0] if re.search(r"amount|total", k, re.I)), None)
    if amount_field is None:
        raise ValueError("CSV needs an 'amount'/'total' column")

    items = [
        {
            "date": row[date_field].strip(),
            "description": row[desc_field].strip(),
            "amount": parse_amount(row[amount_field]),
        }
        for row in rows
        if row.get(date_field, "").strip()
    ]
    return _invoice(vendor, path, items, {"rows": rows})


def read_text(path: Path, vendor: str | None) -> dict:
    """Parse a loose text dump.

    A best-effort extractor for hand-copied bills; when AI judgement is
    needed, the bill-reading agents in agents/ take over instead and write
    the same normalized shape that this function returns.
    """
    raw = path.read_text(encoding="utf-8", errors="replace")
    lines = [ln.strip() for ln in raw.splitlines() if ln.strip()]
    if len(lines) < 2:
        raise ValueError("text dump looks empty")

    amounts = [parse_amount(ln) for ln in lines if re.search(r"total", ln, re.I)]
    total = amounts[-1] if amounts else None
    return _invoice(vendor, path, [], {"raw_lines": lines[:200], "amount": total})


def _invoice(vendor: str | None, path: Path, items: list, extra: dict) -> dict:
    vendor = vendor or re.search(r"(.+?)[_-]\d{4}-\d{2}-\d{2}", path.stem)
    return {
        "schema": "bill/v1",
        "vendor": vendor or path.stem,
        "source": str(path),
        "ingested_at": datetime.now().isoformat(timespec="seconds"),
        "currency": "CNY",
        "items": items,
        **extra,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bill", type=Path, help="bill file (.csv or .txt)")
    parser.add_argument("--vendor", help="override vendor name")
    args = parser.parse_args()

    if not args.bill.exists():
        print(f"error: {args.bill} not found", file=sys.stderr)
        return 1

    suffix = args.bill.suffix.lower()
    try:
        if suffix == ".csv":
            record = read_csv(args.bill, args.vendor)
        else:
            record = read_text(args.bill, args.vendor)
    except (ValueError, KeyError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    out = OUTPUT_DIR / f"{record['vendor']}_{datetime.now():%Y-%m-%d}.json"
    out.write_text(json.dumps(record, ensure_ascii=False, indent=2))
    print(f"wrote {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())