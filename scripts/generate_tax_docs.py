#!/usr/bin/env python3
"""Turn classified bills into tax-filing-ready documents.

Reads out/classified.json and writes a summary CSV usable by a tax advisor /
accounting software, grouped by tax category with per-item breakdown.

Usage:
    python3 scripts/generate_tax_docs.py [--out out/tax_export_YYYY.csv]
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, default=ROOT / "out" / "classified.json")
    parser.add_argument("--out", type=Path, default=ROOT / "out" / "tax_export.csv")
    args = parser.parse_args()

    if not args.input.exists():
        print(f"error: {args.input} not found — run classify.py first", file=sys.stderr)
        return 1

    data = json.loads(args.input.read_text(encoding="utf-8"))
    items = data["items"]

    args.out.parent.mkdir(parents=True, exist_ok=True)
    with args.out.open("w", newline="", encoding="utf-8-sig") as fh:
        writer = csv.writer(fh)
        writer.writerow(["category", "date", "description", "amount", "confidence", "needs_ai_review"])
        for rec in items:
            assert rec["item"].get("date") is not None
            writer.writerow([
                rec["classification"]["category"],
                rec["item"]["date"],
                rec["item"]["description"],
                rec["classification"]["amount"],
                rec["classification"]["confidence"],
                rec["classification"]["needs_ai_review"],
            ])

    summary = {}
    for rec in items:
        cat = rec["classification"]["category"]
        summary[cat] = summary.get(cat, 0.0) + float(rec["classification"]["amount"])
    print(f"wrote {args.out}")
    for cat, total in sorted(summary.items()):
        print(f"  {cat}: {total:.2f}")
    return 0


if __name__ == "__main__":
    sys.exit(main())