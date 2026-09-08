#!/usr/bin/env python3
"""Download emails for one date from every configured account, then headlessly
run the parse-email skill over each downloaded email in parallel.

The date argument drives both the mailbox query (YYYY-MM-DD) and the output
year folder: parse results land in {output-folder}/<year>, where output-folder
comes from config.yaml.

Usage:
    python3 scripts/process-email.py 2026-09-05
    python3 scripts/process-email.py 2026-09-05 --print

Step 1 reads `email.emails` from config.yaml and, for each account, calls the
matching reader in sequence (gmail -> read-gmail.py, yahoo -> read-yahoo.py).
Step 2 runs the parse-email skill headlessly in parallel, one `opencode run`
per downloaded email, over every file the readers returned.
"""

import argparse
import concurrent.futures
import json
import os
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path

# Allow the script to use the shared helper and logger from the repository root.
SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR.parent))
from config_loader import get_config
from logging_helper import get_logger

logger = get_logger("process-email")

READER_BY_TYPE = {"gmail": "read-gmail.py", "yahoo": "read-yahoo.py"}


def reader_script(account_type):
    script = READER_BY_TYPE.get((account_type or "").lower())
    if script is None:
        raise ValueError(f"未支持邮箱类型: {account_type!r}")
    return SCRIPT_DIR / script


def download_account(account, date_text, token_default, print_log=False):
    """Run one reader for one account; return list of saved email JSON paths."""
    script = reader_script(account["type"])
    cmd = [sys.executable, str(script), account["address"], date_text]
    token_env = (account.get("token") or token_default)
    if token_env:
        cmd += ["-t", token_env]
    if print_log:
        cmd += ["-p"]

    logger.info("下载邮件: %s (%s)", account["address"], account["type"])
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        message = proc.stdout.strip() or proc.stderr.strip() or "读取失败"
        logger.error("下载失败 %s: %s", account["address"], message)
        return []
    try:
        result = json.loads(proc.stdout)
    except json.JSONDecodeError as error:
        logger.error("解析 reader 输出失败 %s: %s", account["address"], error)
        return []
    emails = result.get("emails", [])
    logger.info("下载到 %d 封邮件 (account=%s)", len(emails), account["address"])
    return emails


def find_opencode():
    """Locate the opencode binary (PATH first, then the default install dir)."""
    which = shutil.which("opencode")
    if which:
        return which
    default = Path.home() / ".opencode/bin/opencode"
    if default.is_file():
        return str(default)
    raise FileNotFoundError("未找到 opencode 可执行文件")


def parse_email_headless(email_path, output_dir, model=None):
    """Run one headless `opencode run` prompting the parse-email skill."""
    opencode = find_opencode()
    prompt = f"parse-email {email_path} {output_dir}"
    logger.info("start parse-email: %s", Path(email_path).name)
    # Run from the repo/app root so .opencode/skills and config are discovered.
    # --auto 批准未显式拒绝的权限，避免 headless 下 "ask" 类权限卡死；
    # --format json 让 stdout 输出结构化事件，便于解析与落日志。
    cwd = SCRIPT_DIR.parent
    command = [opencode, "run"]
    if model:
        command += ["--model", model]
        logger.info("使用指定模型解析: %s", model)
    command += ["--auto", "--format", "json", prompt]
    proc = subprocess.run(
        command,
        capture_output=True,
        text=True,
        cwd=cwd,
    )
    if proc.returncode != 0:
        tail = (proc.stdout or "")[-2000:] or (proc.stderr or "")[-2000:]
        logger.error("parse-email 失败 (%s): %s", Path(email_path).name, tail)
        return {"email": email_path, "result": -1, "message": tail}

    records = parse_jsonl(proc.stdout)
    summary = summarize_records(records)
    message = "ok"
    if summary:
        message = json.dumps(summary, ensure_ascii=False, default=str)
    logger.info("parse-email 完成 (%s): %s", Path(email_path).name, message)
    return {"email": email_path, "result": 0, "message": message, "output": summary}


def parse_jsonl(text):
    """Parse `opencode run --format json` newline-delimited JSON into records.

    Returns the raw list of decoded objects; non-JSON lines are skipped.
    """
    records = []
    for line in (text or "").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            records.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return records


def summarize_records(records):
    """Extract session/result info from JSONL events; fall back to last message.

    Kept defensive: event shapes vary by opencode version, so this returns a
    dict with whatever is available rather than raising on unexpected schema.
    """
    if not records:
        return None
    summary = {"events": len(records), "messages": []}
    for rec in records:
        if isinstance(rec, dict):
            for key in ("session", "error", "message", "result"):
                if key in rec and rec[key] not in (None, ""):
                    item = {key: rec[key]}
                    if key not in summary:
                        summary[key] = item[key]
                    summary["messages"].append(item)
    if not summary["messages"]:
        summary = {"raw": records[-1]}
    return summary


def run(date_text, print_log=False, max_workers=None, model=None):
    """Download for one date, then headlessly parse every email in parallel."""
    try:
        target_date = datetime.strptime(date_text, "%Y-%m-%d").date()
        logger.info("处理日期: %s", target_date)
    except ValueError as error:
        logger.error("日期格式须为 YYYY-MM-DD: %s", date_text)
        return {"result": -1, "message": str(error), "emails": []}

    cfg = get_config()
    accounts = cfg.get("email", {}).get("emails", []) or []
    output_folder = Path(cfg.get("output-folder", "")).expanduser()
    output_dir = (output_folder / str(target_date.year)).resolve()
    output_dir.mkdir(parents=True, exist_ok=True)

    downloaded = []
    for account in accounts:
        default_token = "GMAIL_APP_PASSWORD" if account["type"].lower() == "gmail" else "YAHOO_MAIL_TOKEN"
        downloaded += download_account(account, date_text, default_token, print_log)

    if not downloaded:
        logger.info("无邮件需要解析: %s", date_text)
        return {"result": 0, "message": "no emails", "emails": []}

    max_workers = max_workers or min(len(downloaded), 4)
    logger.info("并行解析 %d 封邮件 -> %s", len(downloaded), output_dir)
    results = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as pool:
        futures = [
            pool.submit(parse_email_headless, path, str(output_dir), model)
            for path in downloaded
        ]
        for future in concurrent.futures.as_completed(futures):
            results.append(future.result())

    failed = [r["email"] for r in results if r["result"] != 0]
    if failed:
        logger.error("解析失败 %d 封: %s", len(failed), failed[:5])
    summary = {
        "result": -1 if failed else 0,
        "message": f"parsed {len(downloaded) - len(failed)}/{len(downloaded)} emails -> {output_dir}",
        "emails": downloaded,
        "output": str(output_dir),
    }
    logger.info(summary["message"])
    return summary


def main():
    parser = argparse.ArgumentParser(
        prog="process-email",
        description="下载指定日期邮件并并行经 parse-email skill 解析到 {output-folder}/<year>。",
    )
    parser.add_argument("date", help="处理日期，格式 YYYY-MM-DD")
    parser.add_argument(
        "-p",
        "--print",
        action="store_true",
        dest="print_log",
        help="同时将日志输出到终端",
    )
    parser.add_argument(
        "-w",
        "--max-workers",
        type=int,
        default=None,
        help="并行解析的进程数，默认 min(邮件数, 4)",
    )
    parser.add_argument(
        "-m",
        "--model",
        default=None,
        help="指定解析模型；未提供时使用系统默认模型",
    )
    args = parser.parse_args()
    result = run(args.date, args.print_log, args.max_workers, args.model)
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result["result"] >= 0 else 1


if __name__ == "__main__":
    sys.exit(main())