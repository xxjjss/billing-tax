"""A drop-in logging helper that produces rotating log files.

Other Python projects can copy this module (together with config_loader.py and
config.yaml.template) into their own project and start logging immediately:

    from logging_helper import get_logger

    log = get_logger("myapp")
    log.info("hello world")

Logging settings are read from the ``logging`` section of config.yaml (loaded
through config_loader; config.yaml is generated from config.yaml.template on
first use). No fallback defaults: if config.yaml (or its template) is missing,
or the ``logging`` section is incomplete, logging fails with a clear error:

    logging:
        dir          log root directory, ``~`` is expanded     (default ~/.log)
        maxBytes     per-file size, plain bytes or units like 1K/1M/1G (default 1M)
        backupCount  max rotating files kept                    (default 10)
        encoding     log file encoding                          (default utf-8)

Logs are written to ``{dir}/<name>.log`` and rotate once the file
exceeds ``maxBytes``, keeping at most ``backupCount`` backups.
"""

import logging
import logging.handlers
import sys
from pathlib import Path

from config_loader import get_config

_UNITS = {
    "b": 1,
    "k": 1024,
    "kb": 1024,
    "m": 1024 ** 2,
    "mb": 1024 ** 2,
    "g": 1024 ** 3,
    "gb": 1024 ** 3,
}

_LOG_FORMAT = "%(asctime)s %(levelname)s [%(name)s] %(message)s"
_DATE_FORMAT = "%Y-%m-%d %H:%M:%S"


def _parse_size(value):
    """Accept plain byte counts or human sizes like '1M', '10MB', '2.5G'."""
    if isinstance(value, (int, float)):
        return int(value)
    s = str(value).strip().lower()
    if s.isdigit():
        return int(s)
    for unit, mult in _UNITS.items():
        if s.endswith(unit):
            num = s[: -len(unit)].strip()
            if num and (num.isdigit() or num.replace(".", "", 1).isdigit()):
                return int(float(num) * mult)
    raise ValueError("invalid maxBytes value: %r" % (value,))


def _load_logging_config():
    """Require the ``logging`` section of config.yaml; error out without it."""
    try:
        logging_section = get_config().get("logging")
    except FileNotFoundError:
        print("error: config.yaml not found (expected config.yaml.template next to it)", file=sys.stderr)
        sys.exit(1)
    if not logging_section:
        print("error: config.yaml is missing a 'logging' section", file=sys.stderr)
        sys.exit(1)

    cfg = {k: v for k, v in logging_section.items() if k in ("dir", "maxBytes", "backupCount", "encoding")}
    missing = [k for k in ("dir", "maxBytes", "backupCount", "encoding") if k not in cfg]
    if missing:
        print(f"error: config.yaml 'logging' section is missing: {', '.join(missing)}", file=sys.stderr)
        sys.exit(1)
    try:
        cfg["backupCount"] = int(cfg["backupCount"])
    except (TypeError, ValueError):
        print(f"error: invalid backupCount: {cfg['backupCount']!r}", file=sys.stderr)
        sys.exit(1)
    return cfg


def _build_handler(name, cfg):
    log_dir = Path(cfg["dir"]).expanduser().resolve()
    log_file = log_dir / (name + ".log")
    log_file.parent.mkdir(parents=True, exist_ok=True)

    return logging.handlers.RotatingFileHandler(
        str(log_file),
        maxBytes=_parse_size(cfg["maxBytes"]),
        backupCount=int(cfg["backupCount"]),
        encoding=cfg["encoding"],
    ), log_file


def get_logger(name):
    """Return a logging.Logger writing rotating logs under {dir}/{name}."""
    if not isinstance(name, str) or not name.strip():
        raise ValueError("logger name must be a non-empty string")

    logger = logging.getLogger(name)

    if not logger.handlers:
        cfg = _load_logging_config()
        handler, _ = _build_handler(name, cfg)
        handler.setFormatter(logging.Formatter(_LOG_FORMAT, datefmt=_DATE_FORMAT))
        logger.addHandler(handler)
        logger.setLevel(logging.INFO)
        logger.propagate = False

    return logger


__all__ = ["get_logger"]