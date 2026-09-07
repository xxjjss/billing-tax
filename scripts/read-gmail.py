#!/usr/bin/env python3
"""Download all Gmail messages from one day as text JSON files."""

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
logger = get_logger("gmail")

# Gmail filters with "Skip the Inbox" auto-archive mail into labels/category
# tabs (e.g. 购物/Purchases), so it never lives in INBOX. IMAP does not expose
# every category tab as a folder on every account, so search "[Gmail]/All Mail"
# which contains everything (INBOX + archived + labelled) except Spam/Trash.
DEFAULT_FOLDERS = ["[Gmail]/All Mail"]


def run(
    email_address,
    date_text,
    token_env="GMAIL_APP_PASSWORD",
    print_log=False,
    folders=None,
):
    if print_log:
        shared.enable_terminal_logging(logger)
    try:
        target_date = datetime.strptime(date_text, "%Y-%m-%d").date()
        result = shared.read_day(
            email_address,
            target_date,
            "imap.gmail.com",
            token_env,
            logger,
            "Gmail",
            folders=folders,
        )
        if result["result"] < 0:
            logger.error(result["message"])
        else:
            logger.info(result["message"])
        return result
    except (ValueError, RuntimeError, shared.imaplib.IMAP4.error, OSError) as error:
        message = f"读取 Gmail 失败: {error}"
        logger.error(message)
        return {"result": -1, "message": message, "emails": []}


def main():
    parser = argparse.ArgumentParser(description="按日期下载 Gmail 邮件为 JSON")
    parser.add_argument("email_address")
    parser.add_argument("date", help="日期，格式 YYYY-MM-DD")
    parser.add_argument(
        "-t",
        "--token-env",
        default="GMAIL_APP_PASSWORD",
        help="存放 Gmail App Password 的环境变量名，默认 GMAIL_APP_PASSWORD",
    )
    parser.add_argument(
        "-f",
        "--folder",
        action="append",
        dest="folders",
        help="额外搜索的 IMAP 文件夹，可重复；默认搜索 INBOX 及 Gmail 分类标签",
    )
    parser.add_argument(
        "-p",
        "--print",
        action="store_true",
        dest="print_log",
        help="同时将日志输出到终端",
    )
    args = parser.parse_args()
    folders = args.folders if args.folders else DEFAULT_FOLDERS
    return run(args.email_address, args.date, args.token_env, args.print_log, folders)


if __name__ == "__main__":
    result = main()
    print(json.dumps(result, ensure_ascii=False))
    sys.exit(1 if result["result"] < 0 else 0)
