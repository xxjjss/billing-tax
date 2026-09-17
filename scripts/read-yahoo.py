#!/usr/bin/env python3
"""Download all Yahoo Mail messages from one day as text JSON files."""

import argparse
import importlib.util
import json
import sys
from datetime import datetime
from pathlib import Path

# Allow the script to use the shared helper and logger from the repository root.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from logging_helper import get_logger


def load_shared_module():
    path = Path(__file__).with_name("read-email.py")
    spec = importlib.util.spec_from_file_location("read_email_shared", path)
    if spec is None or spec.loader is None:
        raise ImportError(f"无法加载共享模块: {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


shared = load_shared_module()
logger = get_logger("yahoo")


def run(email_address, date_text, token_env="YAHOO_MAIL_TOKEN", print_log=False):
    if print_log:
        shared.enable_terminal_logging(logger)
    try:
        target_date = datetime.strptime(date_text, "%Y-%m-%d").date()
        result = shared.read_day(
            email_address,
            target_date,
            "imap.mail.yahoo.com",
            token_env,
            logger,
            "Yahoo",
        )
        if result["result"] < 0:
            logger.error(result["message"])
        else:
            logger.info(result["message"])
        return result
    except (ValueError, RuntimeError, shared.imaplib.IMAP4.error, OSError) as error:
        message = f"读取 Yahoo 邮件失败: {error}"
        logger.error(message)
        return {"result": -1, "message": message, "emails": []}


def main():
    parser = argparse.ArgumentParser(description="按日期下载 Yahoo 邮件为 JSON")
    parser.add_argument("email_address")
    parser.add_argument("date", help="日期，格式 YYYY-MM-DD")
    parser.add_argument(
        "-t",
        "--token-env",
        default="YAHOO_MAIL_TOKEN",
        help="存放 Yahoo token 的环境变量名，默认 YAHOO_MAIL_TOKEN",
    )
    parser.add_argument(
        "-p",
        "--print",
        action="store_true",
        dest="print_log",
        help="同时将日志输出到终端",
    )
    args = parser.parse_args()
    return run(args.email_address, args.date, args.token_env, args.print_log)


if __name__ == "__main__":
    result = main()
    print(json.dumps(result, ensure_ascii=False))
    sys.exit(1 if result["result"] < 0 else 0)
