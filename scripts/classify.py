#!/usr/bin/env python3
"""Apply deterministic tax-classification rules to normalized bills.

The AI judgement step (agents/ + skills/tax-classification) reviews
ambiguous items and confirms/overrides these rule-based predictions. This
script is the reproducible baseline: same input -> same output.

Usage:
    python3 scripts/classify.py [--rules schemas/tax_rules.json] [bills...]

Reads out/bills/*.json by default and writes out/classified.json.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RULES_PATH = ROOT / "scripts" / "schemas" / "tax_rules.json"


def load_rules(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def classify_item(item: dict, rules: dict) -> dict:
    desc = item.get("description", "").lower()
    amount = float(item.get("amount", 0))
    flags = {name: bool(re.search(res.get("regex", ""), desc, re.I)) for name, res in rules["flags"].items()}

    category = "uncategorized"
    confidence = "low"
    for cat, rule in rules["categories"].items():
        if any(re.search(p, desc, re.I) for p in rule["keywords"]):
            category = cat
            confidence = "medium"
            break
        if amount < rule.get("threshold", 0):
            category = cat
            confidence = "low"
            break

    return {
        "category": category,
        "confidence": confidence,
        "flags": flags,
        "amount": f"{amount:.2f}",
        "vendor_keywords": sorted({k for k in rules["categories"] if any(
            re.search(p, desc, re.I) for p in rules["categories"][k]["keywords"])}),
        "needs_ai_review": confidence != "high",
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bills", nargs="*", type=Path)
    parser.add_argument("--rules", type=Path, default=RULES_PATH)
    args = parser.parse_args()

    rules = load_rules(args.rules)
    bill_paths = args.bills or sorted((ROOT / "out" / "bills").glob("*.json"))
    if not bill_paths:
        print("no bills found — run scripts/ingest_bill.py first", file=sys.stderr)
        return 1

    records = []
    for path in bill_paths:
        bill = json.loads(path.read_text(encoding="utf-8"))
        for item in bill.get("items", []):
            classification = classify_item(item, rules)
            records.append({"bill": path.stem, "item": item, "classification": classification})

    out = ROOT / "out" / "classified.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(
        {"schema": "classified/v1", "generated_at": datetime.now().isoformat(timespec="seconds"), "items": records},
        ensure_ascii=False, indent=2))
    print(f"wrote {out} ({len(records)} items, {sum(r['classification']['needs_ai_review'] for r in records)} need AI review)")
    return 0


if __name__ == "__main__":
    sys.exit(main())