---
name: tax-classification
description: Classify bill items for tax reporting. Use after ingestion, when items need a tax category, confidence score, and anomaly flags before documents are generated.
---

# Tax Classification

Assign each bill item a tax category using deterministic rules as a baseline and
AI judgement to resolve ambiguity.

## When to use

Use after `bill-ingestion`, before `tax-doc-generation`. If all items are
already cleanly classified in `out/classified.json`, this step is done.

## Steps

1. Run the deterministic baseline: `python3 scripts/classify.py`
2. Review `out/classified.json`, focusing on items with
   `confidence != high` or `needs_ai_review: true`.
3. For each such item, decide:
   - the correct `category` from `scripts/schemas/tax_rules.json`
     (or `uncategorized`)
   - the `confidence`
   - applicable `flags` (tax line, VAT included, reimbursable)
   - a `tax_rate` ONLY if the bill states it or it is standard for the class
4. Update the record's `classification` in place. Never drop items.
5. Report categories + totals and every item still flagged for human review.

## Guardrails

- Rules in `tax_rules.json` are a baseline; real-world tax law wins when they
  conflict — but log the discrepancy instead of silently overriding.
- Do not invent tax rates.