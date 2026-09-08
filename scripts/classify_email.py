#!/usr/bin/env python3
"""Classify downloaded email JSON records into coarse buckets.

A lightweight, reproducible text-classification model implemented in the
standard library. Email JSON files are read from a directory (usually
{email.outPath} from config), scored against keyword/sender lexicons from
schemas/email_classifier.json, and written to a report CSV.

Categories:
    - 水电煤账单   utility bills (electric/gas/water/sewer/garbage)
    - 普通账单     merchant bills, statements, receipts, invoices
    - 其他         marketing, newsletters, social, notifications, income payouts

Scoring (see schemas/email_classifier.json):
    * sender signature hit   weight from `weights.sender`, optionally gated by
      `senders_require` so amazon.com only counts as 普通账单 when
      "ordered:"/"grand total" appears (delivery updates stay 其他).
    * phrase hits on subject/body and single-word hits, weighted separately for
      subject vs body (body words are weak so marketing footers stay 其他).
    * a class wins when its score >= min_score; the highest eligible score wins
      and the winner's confidence is the normalized score margin.
    * emails from `personal_domains` or containing `veto_marketing` cues are
      forcibly bucketed to 其他 (recent merchants rarely bill from gmail/…).

Usage:
    python3 scripts/classify_email.py [email-dir] [-o out/email_classification.csv]
"""

from __future__ import annotations

import argparse
import csv
import html
import json
import os
import re
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
ROOT = SCRIPT_DIR.parent
DEFAULT_RULES = SCRIPT_DIR / "schemas" / "email_classifier.json"

sys.path.insert(0, str(ROOT))
from config_loader import get_config  # noqa: E402

TAG_RE = re.compile(r"<[^>]+>")
URL_RE = re.compile(r"https?://\S+")
WS_RE = re.compile(r"\s+")
CJK_RE = re.compile(r"[\u4e00-\u9fff]")
AMOUNT_RES = (
    re.compile(r"\$\s?\d{1,3}(?:,\d{3})*(?:\.\d{1,2})?"),
    re.compile(r"\d{1,3}(?:,\d{3})*(?:\.\d{1,2})?\s*USD"),
)


def clean_text(*parts: str) -> str:
    """Strip HTML, URLs and entities; collapse whitespace; lowercase."""
    text = " ".join(p or "" for p in parts)
    text = html.unescape(text)
    text = URL_RE.sub(" ", text)
    text = TAG_RE.sub(" ", text)
    return WS_RE.sub(" ", text).lower().strip()


def phrase_hits(text: str, phrases: list[str]) -> list[str]:
    return [p for p in phrases if p in text]


def word_hits(text: str, words: list[str]) -> list[str]:
    """English words match on token boundaries; CJK words on substring."""
    found = []
    for w in words:
        if not w:
            continue
        if CJK_RE.search(w):
            if w in text:
                found.append(w)
        elif re.search(rf"(?<![a-z0-9]){w}(?![a-z0-9])", text):
            found.append(w)
    return found


def sender_domain(sender: str) -> str:
    m = re.search(r"@([^\s]+)$", sender.strip().lower())
    return m.group(1) if m else ""


def sender_hits(sender_text: str, subject_text: str, spec: dict) -> list[str]:
    """Sender signatures present in sender+sender_name, gated by `senders_require`.

    Gate keywords are matched against the subject only, so amazon.com fires for
    an "Ordered: ..." subject but not for delivery updates, and a booking.com
    host-side guest message does not count as a booking confirmation.
    """
    hits = []
    for sig in spec.get("senders", []):
        if sig not in sender_text:
            continue
        reqs = spec.get("senders_require", {}).get(sig, [])
        if not reqs or any(r in subject_text for r in reqs):
            hits.append(sig)
    return hits


def find_amounts(text: str, limit: int = 3) -> list[str]:
    best_effort = []
    for rx in AMOUNT_RES:
        best_effort += re.findall(rx, text)
    seen, out = set(), []
    for a in best_effort:
        if a not in seen:
            seen.add(a)
            out.append(a)
        if len(out) >= limit:
            break
    return out


def score_for(text_subject: str, text_body: str, sender_text: str, spec: dict, weights: dict) -> tuple[float, list]:
    """Return (score, signals) for one class spec on one email."""
    s_hits = sender_hits(sender_text, text_subject, spec)
    sp_hits = phrase_hits(text_subject, spec.get("subject_phrases", []))
    sw_hits = word_hits(text_subject, spec.get("subject_words", []))
    bp_hits = phrase_hits(text_body, spec.get("body_phrases", []))
    bw_hits = word_hits(text_body, spec.get("body_words", []))

    score = (len(s_hits) * weights["sender"]
             + len(sp_hits) * weights["subject_phrase"]
             + len(sw_hits) * weights["subject_word"]
             + len(bp_hits) * weights["body_phrase"]
             + len(bw_hits) * weights["body_word"])
    signals = ([f"s:{x}" for x in s_hits] + [f"sp:{x}" for x in sp_hits]
               + [f"sw:{x}" for x in sw_hits] + [f"bp:{x}" for x in bp_hits]
               + [f"bw:{x}" for x in bw_hits])
    return score, signals


def classify(subject: str, body: str, sender: str, sender_name: str, rules: dict) -> tuple[str, float, list]:
    weights = rules["weights"]
    min_score = rules.get("min_score", 2.5)
    personal = rules.get("personal_domains", [])
    veto = rules.get("veto_marketing", [])

    text_subject = clean_text(subject)
    text_body = clean_text(body)
    sender_text = clean_text(sender, sender_name)

    if sender_domain(sender) in personal:
        return "其他", 0.0, ["personal-sender"]
    if any(v in text_subject for v in veto):
        return "其他", 0.0, ["marketing-veto"]

    scored = []
    for label, spec in rules["classes"].items():
        score, signals = score_for(text_subject, text_body, sender_text, spec, weights)
        if score >= min_score:
            scored.append((score, label, signals))

    if not scored:
        return "其他", 0.0, []
    scored.sort(key=lambda r: r[0], reverse=True)
    top = scored[0]
    second = scored[1][0] if len(scored) > 1 else 0.0
    confidence = round((top[0] - second) / (top[0] + 1.0), 3)
    return top[1], confidence, top[2]


def run(email_dir: Path, rules: dict) -> tuple[list[dict], dict]:
    rows, counts = [], {}
    for path in sorted(email_dir.rglob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if not all(k in data for k in ("date", "sender", "subject", "body")):
            continue

        subject = data.get("subject", "")
        body = data.get("body", "")
        category, confidence, signals = classify(
            subject, body, data.get("sender", ""), data.get("sender_name", ""), rules)

        counts[category] = counts.get(category, 0) + 1
        rows.append({
            "category": category,
            "confidence": confidence,
            "date": data.get("date", ""),
            "sender": data.get("sender", ""),
            "subject": subject[:120],
            "amounts": ";".join(find_amounts(f"{subject}\n{body}")),
            "email_path": str(path),
            "signals": ";".join(signals),
        })
    return rows, counts


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("email_dir", nargs="?", type=Path, help="email JSON directory (default: config email.outPath)")
    parser.add_argument("-o", "--output", type=Path, help="report CSV path (default: {output-folder}/email_classification.csv)")
    parser.add_argument("--rules", type=Path, default=DEFAULT_RULES)
    args = parser.parse_args()

    cfg = get_config()
    email_dir = args.email_dir or Path(os.path.expanduser(str(cfg.get("email", {}).get("outPath", "~/billing-tax/email"))))
    if args.output:
        out_path = args.output.expanduser()
    else:
        out_path = Path(os.path.expanduser(str(cfg.get("output-folder", "")))) / "email_classification.csv"

    if not email_dir.is_dir():
        print(f"error: email dir not found: {email_dir}", file=sys.stderr)
        return 1

    rules = json.loads(args.rules.read_text(encoding="utf-8"))
    rows, counts = run(email_dir, rules)
    if not rows:
        print(f"no email JSON files under {email_dir}", file=sys.stderr)
        return 1

    out_path.parent.mkdir(parents=True, exist_ok=True)
    with out_path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=["category", "confidence", "date", "sender", "subject", "amounts", "email_path", "signals"])
        writer.writeheader()
        writer.writerows(rows)

    print(f"wrote {out_path} ({len(rows)} emails)")
    print("summary:")
    for cat in ("水电煤账单", "普通账单", "其他"):
        print(f"  {cat}: {counts.get(cat, 0)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())