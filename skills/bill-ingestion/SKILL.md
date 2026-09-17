---
name: bill-ingestion
description: Ingest a new bill into the pipeline. Use when the user supplies a bill file (PDF, CSV export, text dump, or photo transcript) and wants it normalized for tax processing.
---

# Bill Ingestion

Turn a raw bill into a normalized record the rest of the pipeline can consume.

## When to use

Use whenever a bill arrives: an exported CSV, a scanned/PDF bill, or a copied
text dump. Do not use for bills already in `out/bills/`.

## Steps

1. Determine the raw nature of the input:
   - CSV export -> run `python3 scripts/ingest_bill.py <file>.csv --vendor <name>`
   - text dump -> write the transcript and run the same script (it does a
     best-effort `total` parse); review output for correctness
   - PDF/image -> run the bill-reader agent to transcribe, then write the
     normalized `bill/v1` JSON yourself
2. Ensure the output matches `scripts/schemas/bill.schema.json`.
3. Confirm the vendor name, per-item amounts, and tax rate (if stated) are
   present and unmodified.
4. Report the output path, item count, and any unresolved fields.

## Output shape

See `agents/bill-reader.md` for the `bill/v1` shape. Facts from the bill only —
no classification here.