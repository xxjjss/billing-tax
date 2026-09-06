---
name: tax-doc-generation
description: Produce the final tax-filing documents from classified bills. Use when the user wants the export CSV or filing-ready output and has resolved (or accepts) the AI-review items.
---

# Tax Document Generation

Turn classified items into filing-ready output the user (or their advisor) can
submit.

## When to use

Use after `tax-classification`, when the user asks for the export or wants to
file. Confirm the jurisdiction/filing form if the output shape depends on it.

## Steps

1. Run `python3 scripts/generate_tax_docs.py` to produce `out/tax_export.csv`.
2. Inspect the output: every source item must be present.
3. Items with `needs_ai_review: true` or `uncategorized` must be listed at the
   top of the summary and confirmed by the user before filing.
4. Reconcile totals: sum of amounts per category must equal the source total.
   State the reconciliation explicitly.
5. Report output paths, per-category totals, and remaining review items.

## Guardrails

- Never silently drop or merge items.
- Never invent tax forms; ask which form applies if it changes the export shape.