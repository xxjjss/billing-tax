#!/usr/bin/env python3
"""Decode email attachments (base64) from a saved email JSON to disk.

Usage:
    python3 scripts/decode-attachment.py <email.json>
          [--outpath <dir>]

The attachment output directory is read from config.yaml (unless --outpath is
given), generated on first run from config.yaml.template:

    decode-attachment:
        outPath: "{app-folder}/out/attachments"

Saved attachments are named "<email>-<date>_<original filename>", where the
prefix is the parent-directory name of the input JSON, e.g.
xxjjss@gmail.com-2026-08-15_receipt.pdf.

Output (printed to stdout):
    {"result": 0, "message": "succeed", "attachments": ["full/path/a", ...]}

Errors (config missing, bad JSON, decode failure, ...) return result -1 with a
message; success with no attachments returns result 0 with an empty list.
"""

import argparse
import base64
import json
import re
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

DEFAULT_OUT_PATH = "{app-folder}/out/attachments"
PREFIX_RE = re.compile(r"[\\/:*?\"<>|\x00-\x1f]")


def emit(result, message, attachments=None):
    print(json.dumps(
        {"result": result, "message": message, "attachments": attachments or []},
        ensure_ascii=False,
    ))


def safe_filename(name, fallback="attachment"):
    name = PREFIX_RE.sub("_", name or "")
    name = re.sub(r"\s+", "_", name).strip(" ._")
    name = re.sub(r"_+", "_", name)
    return name[:180] or fallback


def unique_path(out_dir, base):
    """Return base, or base_2/base_3/... when the name is already taken."""
    path = out_dir / base
    if not path.exists():
        return path
    stem, dot, suffix = base.rpartition(".")
    for n in range(2, 1000):
        candidate = out_dir / f"{stem}_{n}{dot}{suffix}" if dot else out_dir / f"{stem}_{n}"
        if not candidate.exists():
            return candidate
    raise RuntimeError("cannot find a free filename for %s" % base)


def resolve_out_path(cfg, cli_out):
    if cli_out is not None:
        return Path(cli_out)
    section = cfg.get("decode-attachment")
    if isinstance(section, dict) and section.get("outPath"):
        value = section["outPath"]
    else:
        value = DEFAULT_OUT_PATH
    value = str(value).replace("{app-folder}", str(cfg.get("app-folder", ".")))
    return Path(value).expanduser()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("email_json", type=Path, help="path to the saved email JSON")
    parser.add_argument("-o", "--outpath", type=Path,
                        help="attachment output directory (default: config decode-attachment.outPath)")
    args = parser.parse_args()

    try:
        cfg = get_config()
    except Exception as exc:
        emit(-1, f"配置读取失败: {exc}")
        return 1

    # Logger is created only after config is confirmed available, since
    # logging_helper itself hard-errors without config.
    from logging_helper import get_logger
    logger = get_logger("decode-attachment")

    if not args.email_json.is_file():
        logger.error("文件不存在: %s", args.email_json)
        emit(-1, f"文件不存在: {args.email_json}")
        return 1

    try:
        record = json.loads(args.email_json.read_text(encoding="utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        logger.error("JSON 解析失败: %s", exc)
        emit(-1, f"JSON 解析失败: {exc}")
        return 1

    if not isinstance(record, dict):
        logger.error("JSON 顶层不是对象")
        emit(-1, "JSON 顶层不是对象")
        return 1

    out_path = resolve_out_path(cfg, args.outpath)
    try:
        out_path.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        logger.error("无法创建输出目录 %s: %s", out_path, exc)
        emit(-1, f"无法创建输出目录 {out_path}: {exc}")
        return 1

    prefix = args.email_json.resolve().parent.name or "email"
    attachments = record.get("attachments") or []
    if not isinstance(attachments, list):
        logger.error("attachments 字段不是数组")
        emit(-1, "attachments 字段不是数组")
        return 1

    if not attachments:
        logger.info("邮件没有附件: %s", args.email_json)
        emit(0, "succeed")
        return 0

    saved = []
    for index, attachment in enumerate(attachments, start=1):
        if not isinstance(attachment, dict):
            logger.error("第 %d 个附件格式错误", index)
            emit(-1, f"第 {index} 个附件格式错误")
            return 1

        name = safe_filename(attachment.get("filename"), fallback=f"attachment_{index}")
        data_b64 = attachment.get("data_base64")
        if not data_b64:
            logger.error("附件 %s 缺少 data_base64", name)
            emit(-1, f"附件 {name} 缺少 data_base64")
            return 1

        try:
            data = base64.b64decode(data_b64, validate=False)
        except (ValueError, TypeError) as exc:
            logger.error("附件 %s 解码失败: %s", name, exc)
            emit(-1, f"附件 {name} 解码失败: {exc}")
            return 1

        target = unique_path(out_path, f"{prefix}_{name}")
        try:
            target.write_bytes(data)
        except OSError as exc:
            logger.error("保存附件 %s 失败: %s", target, exc)
            emit(-1, f"保存附件 {target} 失败: {exc}")
            return 1
        saved.append(str(target.resolve()))
        logger.info("已保存附件: %s", target)

    emit(0, "succeed", saved)
    return 0


if __name__ == "__main__":
    sys.exit(main())