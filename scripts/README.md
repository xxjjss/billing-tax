# scripts/

Deterministic plumbing for the bill -> tax pipeline. AI judgement happens in
`agents/` + `skills/`; these scripts are the reproducible, testable baseline
that sits under or behind it.

## Pipeline

    1. ingest_bill.py   raw bill (CSV export / text dump) -> out/bills/*.json
    2. classify.py      rule-based tax classification          -> out/classified.json
    3. generate_tax_docs.py  classified items                  -> out/tax_export.csv

## Usage

    python3 scripts/ingest_bill.py bills/example.csv --vendor "ACME"
    python3 scripts/classify.py
    python3 scripts/generate_tax_docs.py

Rules live in `schemas/tax_rules.json`; the normalized bill shape is described
by `schemas/bill.schema.json`.

## Conventions

- stdlib only, no third-party dependencies.
- `out/` is gitignored (generated artifacts). Keep raw bills under `bills/`.