#!/usr/bin/env python3
"""Process-safe append to a logger's rotating log file.

Usage:
    python3 scripts/write-log.py <logger> <message>

Writes "<timestamp> INFO [<logger>] <message>\\n" to the same destination
logging_helper uses: {dir}/{logger}/{logger}.log (dir/maxBytes/backupCount/
encoding from the ``logging`` section of config.yaml). Designed to be called by
an AI from multiple concurrent processes: a per-logger flock serializes both
appends and log rotation, so lines are never interleaved and rotation cannot
lose writes the way a naive multi-process RotatingFileHandler can.

Exit code 0 on success, 1 on error.
"""

import argparse
import contextlib
import fcntl
import logging
import os
import sys
from pathlib import Path

# Allow helpers at the repository/install root.
_install_root = Path(__file__).resolve().parent
for _ in range(5):
    if (_install_root / "config_loader.py").exists() or (_install_root / "config.yaml").exists():
        break
    _install_root = _install_root.parent
sys.path.insert(0, str(_install_root))
from config_loader import get_config
from logging_helper import _DATE_FORMAT, _LOG_FORMAT, _load_logging_config, _parse_size

LOGGER_NAME = "write-log"


def append_message(name, message):
    """Resolve the log file, rotate if needed, and append one line under flock."""
    cfg = _load_logging_config()
    log_dir = Path(cfg["dir"]).expanduser().resolve()
    log_file = log_dir / name / (name + ".log")
    log_file.parent.mkdir(parents=True, exist_ok=True)

    record = logging.LogRecord(name, logging.INFO, "", 0, message, None, None)
    line = logging.Formatter(_LOG_FORMAT, datefmt=_DATE_FORMAT).format(record) + "\n"

    max_bytes = _parse_size(cfg["maxBytes"])
    backup_count = int(cfg["backupCount"])
    lock_file = log_file.with_name(log_file.name + ".lock")

    # Every writer opens the file while holding the lock, so all of them see
    # the post-rotation filename and the same file position.
    with _flock(lock_file):
        _maybe_rotate(log_file, max_bytes, backup_count)
        with open(log_file, "a", encoding=cfg["encoding"]) as fh:
            fh.write(line)


def _maybe_rotate(log_file, max_bytes, backup_count):
    if not log_file.exists() or log_file.stat().st_size < max_bytes:
        return
    for index in range(backup_count - 1, 0, -1):
        source = log_file.with_name(log_file.name + f".{index}")
        if source.exists():
            os.replace(source, log_file.with_name(log_file.name + f".{index + 1}"))
    os.replace(log_file, log_file.with_name(log_file.name + ".1"))


@contextlib.contextmanager
def _flock(lock_file):
    fd = os.open(lock_file, os.O_CREAT | os.O_RDWR, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def main():
    parser = argparse.ArgumentParser(
        prog="write-log",
        description="进程安全地写一条日志到指定 logger 的日志文件。",
    )
    parser.add_argument("logger", help="logger 名称，对应 {dir}/{logger}/{logger}.log")
    parser.add_argument("message", help="要写入的日志消息")
    args = parser.parse_args()

    try:
        append_message(args.logger, args.message)
    except Exception as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())