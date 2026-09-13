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
Step 2 runs the parse-email skill headlessly, one `opencode run` per downloaded
email, over every file the readers returned.

模型选择完全来自 config.yaml 的 model 段：默认模型 -> 备用模型。
单封邮件超时或返回 429 时立即切换下一个模型，只重试该封失败邮件，
不会重跑其它已处理/成功的邮件。
"""

import argparse
import concurrent.futures
import json
import os
import queue
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

# Allow the script to use the shared helper and logger from the repository root.
SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR.parent))
from config_loader import get_config
from logging_helper import get_logger

logger = get_logger("process-email")

READER_BY_TYPE = {"gmail": "read-gmail.py", "yahoo": "read-yahoo.py"}

# 单封邮件总超时；无任何输出超过 IDLE_TIMEOUT_SECONDS 视为卡死。
PARSE_EMAIL_TIMEOUT_SECONDS = 15 * 60
IDLE_TIMEOUT_SECONDS = 120
# 出现 429 后若长时间没有新输出，判定为限流失败并切换模型。
RATE_LIMIT_IDLE_SECONDS = 30
# 模型回退链完全来自 config.yaml 的 model 段：default -> backup。
# 触发切换模型的失败原因。
SWITCH_MODEL_REASONS = ("timeout", "rate_limit")
RATE_LIMIT_PATTERN = re.compile(
    r"rate[ _-]?limit|too many requests|\"status(?:Code)?\"\s*:\s*429",
    re.IGNORECASE,
)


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


def build_model_chain(primary=None, config=None):
    """Build the model chain from config.yaml's `model` section.

    The default model is tried first; on timeout / 429 the backup model is
    tried for the same email. `primary` (CLI --model) overrides the configured
    default. No built-in model names are used.
    """
    model_config = (config or {}).get("model", {}) or {}
    default_model = model_config.get("default")
    backup_model = model_config.get("backup")
    if not default_model:
        raise ValueError("config.yaml 缺少 model.default")
    chain = [primary or default_model]
    if backup_model and backup_model not in chain:
        chain.append(backup_model)
    return chain


def is_rate_limit(text):
    """Return whether opencode output indicates a 429 / rate limit."""
    return bool(text) and RATE_LIMIT_PATTERN.search(text) is not None


def _terminate_process(proc):
    """Stop the opencode process group, escalating to SIGKILL if needed."""
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError):
        return
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            pass


def parse_email_headless(email_path, output_dir, model=None):
    """Run one headless `opencode run` prompting the parse-email skill.

    stdout/stderr are streamed so that a hang or a 429 aborts the run early
    instead of waiting for the full timeout. Returns a dict carrying a `reason`
    of "timeout" | "rate_limit" | "error" on failure (result == -1).
    """
    opencode = find_opencode()
    prompt = f"parse-email {email_path} {output_dir}"
    logger.info("start parse-email [%s]: %s", model or "default", Path(email_path).name)
    # Run from the repo/app root so .opencode/skills and config are discovered.
    # --auto 批准未显式拒绝的权限，避免 headless 下 "ask" 类权限卡死；
    # --format json 让 stdout 输出结构化事件，便于解析与落日志。
    cwd = SCRIPT_DIR.parent
    command = [opencode, "run"]
    if model:
        command += ["--model", model]
    command += ["--auto", "--format", "json", prompt]
    proc = subprocess.Popen(
        command,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        cwd=cwd,
        start_new_session=True,
    )

    output = queue.Queue()
    active_readers = [2]
    readers_lock = threading.Lock()
    readers_done = threading.Event()

    def _reader(name, stream):
        try:
            for line in iter(stream.readline, ""):
                output.put((name, line))
        finally:
            with readers_lock:
                active_readers[0] -= 1
                if active_readers[0] <= 0:
                    readers_done.set()
            try:
                stream.close()
            except OSError:
                pass

    threading.Thread(target=_reader, args=("stdout", proc.stdout), daemon=True).start()
    threading.Thread(target=_reader, args=("stderr", proc.stderr), daemon=True).start()

    stdout_lines = []
    stderr_lines = []
    rate_limit_seen = False
    reason = None
    last_activity = time.monotonic()
    deadline = last_activity + PARSE_EMAIL_TIMEOUT_SECONDS
    while True:
        now = time.monotonic()
        if now >= deadline:
            reason = "timeout"
            break
        idle_limit = RATE_LIMIT_IDLE_SECONDS if rate_limit_seen else IDLE_TIMEOUT_SECONDS
        if now - last_activity >= idle_limit:
            reason = "rate_limit" if rate_limit_seen else "timeout"
            break
        try:
            name, line = output.get(timeout=0.5)
        except queue.Empty:
            if proc.poll() is not None:
                reason = "exited"
                break
            continue
        last_activity = time.monotonic()
        if name == "stdout":
            stdout_lines.append(line)
        else:
            stderr_lines.append(line)
        if is_rate_limit(line):
            rate_limit_seen = True

    if reason in ("timeout", "rate_limit"):
        _terminate_process(proc)

    readers_done.wait(timeout=3)
    while True:
        try:
            name, line = output.get_nowait()
        except queue.Empty:
            break
        if name == "stdout":
            stdout_lines.append(line)
        else:
            stderr_lines.append(line)

    stdout = "".join(stdout_lines)
    stderr = "".join(stderr_lines)
    returncode = proc.poll()

    if reason == "timeout":
        message = f"opencode 超时 ({PARSE_EMAIL_TIMEOUT_SECONDS}s): {Path(email_path).name}"
        logger.error("[%s]parse-email 失败 (%s): %s", model or "default", Path(email_path).name, message)
        return {"email": email_path, "result": -1, "message": message, "reason": "timeout", "model": model}

    if reason == "rate_limit" or (returncode != 0 and is_rate_limit(stdout + stderr)):
        message = f"限流(429)，已中止并准备切换模型: {Path(email_path).name}"
        logger.error("[%s]parse-email 失败 (%s): %s", model or "default", Path(email_path).name, message)
        return {"email": email_path, "result": -1, "message": message, "reason": "rate_limit", "model": model}

    if returncode != 0:
        tail = stdout[-2000:] or stderr[-2000:]
        logger.error("[%s]parse-email 失败 (%s): %s", model or "default", Path(email_path).name, tail)
        return {"email": email_path, "result": -1, "message": tail, "reason": "error", "model": model}

    records = parse_jsonl(stdout)
    summary = summarize_records(records)
    message = "ok"
    if summary:
        message = json.dumps(summary, ensure_ascii=False, default=str)
    parsed_email_path = Path(email_path).with_name(f"parsed-{Path(email_path).name}")
    if parsed_email_path.exists():
        message = f"解析完成，但目标文件已存在，无法重命名: {parsed_email_path}"
        logger.error("[%s]parse-email 失败 (%s): %s", model or "default", Path(email_path).name, message)
        return {
            "email": email_path,
            "result": -1,
            "message": message,
            "reason": "error",
            "model": model,
        }
    try:
        Path(email_path).rename(parsed_email_path)
    except OSError as error:
        message = f"解析完成，但重命名文件失败: {error}"
        logger.error("[%s]parse-email 失败 (%s): %s", model or "default", Path(email_path).name, message)
        return {
            "email": email_path,
            "result": -1,
            "message": message,
            "reason": "error",
            "model": model,
        }
    logger.info("parse-email 完成 (%s): %s", model or "default", parsed_email_path.name, message)
    return {
        "email": str(parsed_email_path),
        "result": 0,
        "message": message,
        "output": summary,
        "model": model,
    }


def parse_email_with_fallback(email_path, output_dir, model_chain):
    """Parse one email, walking the model chain only on timeout / 429.

    On those failures the next model is tried for this same email only; other
    emails are never re-run.
    """
    last_result = None
    for index, model in enumerate(model_chain):
        try:
            result = parse_email_headless(email_path, output_dir, model)
        except Exception as error:  # keep the batch alive on unexpected errors
            logger.error("[%s] parse-email 异常 (%s): %s", model or "default", Path(email_path).name, error)
            result = {
                "email": email_path,
                "result": -1,
                "message": str(error),
                "reason": "error",
                "model": model,
            }
        if result["result"] == 0:
            return result
        last_result = result
        if result.get("reason") not in SWITCH_MODEL_REASONS:
            break
        if index + 1 < len(model_chain):
            index += 1
            logger.warning(
                "parse-email %s 失败(%s)，更换模型重试 %s -> %s",
                Path(email_path).name,
                result.get("reason"),
                model or "default",
                model_chain[index] or "default",
            )
    return last_result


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

    model_chain = build_model_chain(model, cfg)
    max_workers = max_workers or 1
    logger.info(
        "并行解析 %d 封邮件 -> %s（模型链: %s）",
        len(downloaded),
        output_dir,
        " -> ".join(item or "default" for item in model_chain),
    )
    results = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as pool:
        futures = [
            pool.submit(parse_email_with_fallback, path, str(output_dir), model_chain)
            for path in downloaded
        ]
        for future in concurrent.futures.as_completed(futures):
            results.append(future.result())

    failed = [r for r in results if r["result"] != 0]
    if failed:
        logger.error(
            "解析失败 %d 封: %s",
            len(failed),
            [(Path(r["email"]).name, r.get("reason")) for r in failed[:5]],
        )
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
        help="并行解析的进程数，默认 1",
    )
    parser.add_argument(
        "-m",
        "--model",
        default=None,
        help="覆盖默认(首个)模型；回退链仍为 默认 -> 备用",
    )
    args = parser.parse_args()
    logger.info("=======> 处理邮件 [%s]: %s", args.model or "configured default", args.date)
    result = run(args.date, args.print_log, args.max_workers, args.model)
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result["result"] >= 0 else 1


if __name__ == "__main__":
    sys.exit(main())
