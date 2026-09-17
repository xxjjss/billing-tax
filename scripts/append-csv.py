#!/usr/bin/env python3
"""Process-safe append of one record to a billing/income CSV file.

Usage:
    python3 scripts/append-csv.py <csv-file> <field> [<field> ...]

Appends exactly one data row to <csv-file>, using proper CSV quoting and an
interprocess file lock (flock) so concurrent writers never interleave or
clobber each other. If <csv-file> does not exist yet, it is created with the
standard billing-tax/income header first.

This is the ONLY sanctioned way to add rows to billing-tax.csv / income.csv.
AI agents must call this script instead of the write/edit tools or raw shell
redirection: those can silently truncate or overwrite the whole file.

Exit codes:
    0  success (row appended, or file already existed and was left untouched)
    2  the record already exists (same source column) - nothing changed
    1  error
"""

import argparse
import contextlib
import csv
import fcntl
import os
import sys
from pathlib import Path

HEADER_FIELDS = [
    "charge_type",
    "charge_subtype",
    "amount",
    "merchant",
    "order_date",
    "settle_date",
    "other_cost",
    "address",
    "source",
    "attachments",
    "note",
]


def _source_column(csv_file):
    """Return the index of the ``source`` column once the header is known."""
    with open(csv_file, encoding="utf-8", newline="") as fh:
        header = next(csv.reader(fh), None)
    if header is None:
        raise ValueError(f"无法读取表头: {csv_file}")
    try:
        return header.index("source")
    except ValueError as exc:
        raise ValueError(f"表头中缺少 source 列: {csv_file}") from exc


def _record_exists(csv_file, source):
    """True if any data row already has the given source value."""
    with open(csv_file, encoding="utf-8", newline="") as fh:
        reader = csv.reader(fh)
        next(reader, None)
        for row in reader:
            if row and _source_column(csv_file) < len(row):
                if row[_source_column(csv_file)] == source:
                    return True
    return False


@contextlib.contextmanager
def _flock(lock_file):
    fd = os.open(lock_file, os.O_CREAT | os.O_RDWR, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def append_row(csv_file, fields):
    """Append one CSV row under an exclusive flock."""
    csv_file = Path(csv_file).expanduser().resolve()
    lock_file = csv_file.with_name(csv_file.name + ".lock")
    csv_file.parent.mkdir(parents=True, exist_ok=True)

    with _flock(lock_file):
        existed = csv_file.exists()
        if not existed:
            with open(csv_file, "w", encoding="utf-8", newline="") as fh:
                csv.writer(fh, lineterminator="\n").writerow(HEADER_FIELDS)
        elif csv_file.stat().st_size == 0:
            with open(csv_file, "w", encoding="utf-8", newline="") as fh:
                csv.writer(fh, lineterminator="\n").writerow(HEADER_FIELDS)
            existed = False

        with open(csv_file, encoding="utf-8", newline="") as fh:
            reader = csv.reader(fh)
            header = next(reader, None)
        if header is None:
            raise ValueError(f"空文件无法写入: {csv_file}")

        if len(fields) != len(header):
            raise ValueError(
                f"字段数量不符: 传入 {len(fields)} 个, 表头 {len(header)} 个 "
                f"(期望以空格分隔的 {len(header)} 个字段)"
            )

        source = fields[header.index("source")] if "source" in header else None
        if existed and source and _record_exists(csv_file, source):
            return 2

        with open(csv_file, "a", encoding="utf-8", newline="") as fh:
            csv.writer(fh, lineterminator="\n").writerow(fields)
    return 0


def main():
    parser = argparse.ArgumentParser(
        prog="append-csv",
        description="进程安全地追加一条记录到 billing-tax.csv / income.csv。",
    )
    parser.add_argument("csv_file", help="目标 CSV 文件（billing-tax.csv 或 income.csv）")
    parser.add_argument("fields", nargs="+", help="一条记录的字段值，按表头顺序以空格分隔")
    args = parser.parse_args()

    try:
        code = append_row(args.csv_file, args.fields)
    except Exception as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    if code == 2:
        print("already exists, skipped")
    return code


if __name__ == "__main__":
    sys.exit(main())