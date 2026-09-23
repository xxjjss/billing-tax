#!/usr/bin/env python3
"""Download emails for one date from every configured account, then headlessly
run the parse-email skill over each downloaded email, one thread per model.

The date argument drives both the mailbox query (YYYY-MM-DD) and the output
year folder: parse results land in {output-folder}/<year>, where output-folder
comes from config.yaml.

Usage:
    python3 scripts/process-email.py 2026-09-05
    python3 scripts/process-email.py 2026-09-05 --print

Step 1 reads `email.emails` from config.yaml and, for each account, calls the
matching reader in sequence (gmail -> read-gmail.py, yahoo -> read-yahoo.py).
Downloaded email paths are pushed onto a thread-safe stack (`downloaded`,
a queue.LifoQueue).

Step 2 starts one thread per model listed in config.yaml `model.available`:
each thread pops one email at a time from the top of the stack and parses it
headlessly with its own model (`opencode run` via parse_email_headless).
An atomic counter (`email_count`, seeded with the stack size) is decremented
on each success. On any error the unprocessed email is pushed back onto the
stack and that thread exits; an empty stack ends a thread only when the
counter has reached zero, otherwise the thread sleeps 10s and retries (so
pushed-back emails are picked up by surviving threads). After all model
threads finish, leftover emails (if any) are parsed once each with
`model.backup`. All log lines carry the model in use.
"""

import argparse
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
from config_loader import config_file, get_config
from logging_helper import get_logger

logger = get_logger("process-email")

READER_BY_TYPE = {"gmail": "read-gmail.py", "yahoo": "read-yahoo.py"}

# 单封邮件总超时；无任何输出超过 IDLE_TIMEOUT_SECONDS 视为卡死。
PARSE_EMAIL_TIMEOUT_SECONDS = 15 * 60
IDLE_TIMEOUT_SECONDS = 120
# 出现 429 后若长时间没有新输出，判定为限流失败并切换模型。
RATE_LIMIT_IDLE_SECONDS = 30
RATE_LIMIT_PATTERN = re.compile(
    r"rate[ _-]?limit|too many requests|\"status(?:Code)?\"\s*:\s*429",
    re.IGNORECASE,
)

# 收尾(backup)模型全局失败上限：失败累计达到 config model.backup-retry 即停止
# backup 阶段（合计，不限单封邮件），两次尝试之间按 2 的幂退避，
# 单次退避封顶 BACKUP_RETRY_MAX_BACKOFF_SECONDS。
DEFAULT_BACKUP_RETRIES = 3
BACKUP_RETRY_BASE_DELAY_SECONDS = 5
BACKUP_RETRY_MAX_BACKOFF_SECONDS = 60


def reader_script(account_type):
    script = READER_BY_TYPE.get((account_type or "").lower())
    if script is None:
        raise ValueError(f"未支持邮箱类型: {account_type!r}")
    return SCRIPT_DIR / script


def run_learn(output_dir):
    """Run parse-email-learn.py for output_dir before parsing (best effort).

    Processes answered questions in questions.md so experience.md is fresh
    before new emails are classified. Never raises; failures only warn.
    """
    script = SCRIPT_DIR / "parse-email-learn.py"
    logger.info("学习 questions.md: %s", output_dir)
    try:
        proc = subprocess.run(
            [sys.executable, str(script), str(output_dir)],
            capture_output=True,
            text=True,
            timeout=30 * 60,
        )
    except Exception as error:
        logger.warning("parse-email-learn 调用异常: %s", error)
        return
    for line in (proc.stdout or "").splitlines():
        line = line.strip()
        if line:
            logger.info("[learn] %s", line)
    if proc.returncode != 0:
        tail = (proc.stderr or proc.stdout or "")[-2000:].strip()
        logger.warning("parse-email-learn 退出码 %d: %s", proc.returncode, tail)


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
        logger.error("[%s]解析完成，但重命名失败 (%s): %s", model or "default", Path(email_path).name, message)
        return {
            "email": email_path,
            "result": 0,
            "message": message,
            "reason": "error",
            "model": model,
        }
    try:
        Path(email_path).rename(parsed_email_path)
    except OSError as error:
        message = f"解析完成，但重命名文件失败: {error}"
        logger.error("[%s]解析完成，但重命名失败 (%s): %s", model or "default", Path(email_path).name, message)
        return {
            "email": email_path,
            "result": 0,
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


def _scan_available_models(lines):
    """Collect scalar `- "..."` items under model.available from raw config text.

    config_loader._parse_yaml drops scalar list items, so the raw lines are
    scanned instead. Returns models in file order (duplicates kept; the
    caller dedupes).
    """
    models = []
    in_model = False
    model_indent = 0
    in_list = False
    for raw in lines:
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(raw) - len(raw.lstrip(" "))
        if in_list:
            if stripped.startswith("- "):
                item = stripped[2:].strip().strip("\"'").strip()
                if item:
                    models.append(item)
                continue
            in_list = False
        if not in_model:
            if re.match(r"^model\s*:\s*$", stripped):
                in_model = True
                model_indent = indent
            continue
        if indent <= model_indent:
            in_model = False
            continue
        match = re.match(r"^available\s*:\s*(.*)$", stripped)
        if match:
            rest = match.group(1).split("#", 1)[0].strip()
            if rest:
                for part in re.split(r"[\[\],]", rest):
                    item = part.strip().strip("\"'").strip()
                    if item and item != ":":
                        models.append(item)
            else:
                in_list = True
    return models


def _read_available_models(cfg):
    """Return the model.available list (order-preserved, deduped)."""
    model_cfg = cfg.get("model") or {}
    models = []
    value = model_cfg.get("available")
    if isinstance(value, list):
        # config_loader 把 scalar list 项解析成空 dict，只收字符串项；
        # 全是空 dict 时视为无结果，继续走 raw 扫描。
        models = [item.strip() for item in value if isinstance(item, str) and item.strip()]
    if not models:
        try:
            lines = config_file().read_text(encoding="utf-8").splitlines()
        except OSError as error:
            logger.error("读取 config.yaml 失败，无法获取 model.available: %s", error)
            return []
        models = _scan_available_models(lines)
    seen = set()
    unique = []
    for name in models:
        if name not in seen:
            seen.add(name)
            unique.append(name)
    return unique


def _read_backup_retries(cfg):
    """Return model.backup-retry: cumulative backup failures before stopping (default 3)."""
    value = (cfg.get("model") or {}).get("backup-retry", DEFAULT_BACKUP_RETRIES)
    try:
        retries = int(value)
    except (TypeError, ValueError):
        logger.warning("model.backup-retry 非法(%r)，回退默认 %d", value, DEFAULT_BACKUP_RETRIES)
        return DEFAULT_BACKUP_RETRIES
    return max(1, retries)


def _backup_backoff_seconds(attempt):
    """Exponential backoff for the given 1-based attempt, capped."""
    return min(
        BACKUP_RETRY_BASE_DELAY_SECONDS * (2 ** (attempt - 1)),
        BACKUP_RETRY_MAX_BACKOFF_SECONDS,
    )


def _model_worker(model, stack, output_dir, email_count, email_count_lock, stats, stats_lock):
    """Pop emails from the stack top and parse each with this thread's model.

    On any error the current (unprocessed) email is pushed back onto the stack
    and the thread exits (unchanged). An empty stack ends the thread only when
    the atomic email counter has reached zero (all emails done); otherwise the
    thread sleeps 10s and retries, so emails pushed back by failed threads are
    picked up instead of stranded.
    """
    while True:
        try:
            email_path = stack.get_nowait()
        except queue.Empty:
            with email_count_lock:
                remaining = email_count[0]
            if remaining <= 0:
                logger.info("[%s] 栈为空且计数为零，邮件处理完毕，线程退出", model)
                return
            logger.info("[%s] 栈为空但仍有 %d 封未处理，休眠10秒后重试", model, remaining)
            time.sleep(10)
            continue
        try:
            result = parse_email_headless(email_path, output_dir, model)
            ok = result.get("result") == 0
            detail = result.get("message", "")
        except Exception as error:
            ok = False
            detail = str(error)
            logger.error("[%s] parse-email 异常 (%s): %s", model, Path(email_path).name, error)
        if ok:
            with email_count_lock:
                email_count[0] -= 1
            with stats_lock:
                stats["done"] += 1
        else:
            stack.put(email_path)
            with stats_lock:
                stats["pushed_back"] += 1
            logger.warning("[%s] 出错，邮件写回栈并退出线程: %s (%s)", model, Path(email_path).name, detail)
            return


def run(date_text, print_log=False):
    """Download for one date, then parse the stack: one thread per available
    model, and the backup model for whatever is left over."""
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

    downloaded = queue.LifoQueue()
    all_emails = []
    for account in accounts:
        default_token = "GMAIL_APP_PASSWORD" if account["type"].lower() == "gmail" else "YAHOO_MAIL_TOKEN"
        for path in download_account(account, date_text, default_token, print_log):
            downloaded.put(path)
            all_emails.append(path)

    if not all_emails:
        logger.info("无邮件需要解析: %s", date_text)
        return {"result": 0, "message": "no emails", "emails": []}

    run_learn(str(output_dir))

    available = _read_available_models(cfg)
    backup = (cfg.get("model") or {}).get("backup")
    logger.info(
        "并行解析 %d 封邮件 -> %s（模型: %s；备用: %s）",
        len(all_emails),
        output_dir,
        ", ".join(available) if available else "无",
        backup or "无",
    )

    stats = {"done": 0, "pushed_back": 0}
    stats_lock = threading.Lock()
    # 原子计数：栈中邮件总数；成功处理一封减一。空栈的线程据此判断是退出
    # 还是休眠重试（写回栈的邮件会被重试线程取走，不会遗漏）。
    email_count = [len(all_emails)]
    email_count_lock = threading.Lock()
    threads = []
    for model in available:
        thread = threading.Thread(
            target=_model_worker,
            args=(model, downloaded, str(output_dir), email_count, email_count_lock, stats, stats_lock),
            name=f"parse-{model}",
            daemon=True,
        )
        thread.start()
        threads.append(thread)
    for thread in threads:
        thread.join()

    # available 线程全部结束后，栈中剩余邮件用 backup 模型逐个处理一遍。
    remaining = []
    while True:
        try:
            remaining.append(downloaded.get_nowait())
        except queue.Empty:
            break
    if remaining:
        if not backup:
            logger.error("栈中剩余 %d 封未处理邮件，但 config.yaml 缺少 model.backup", len(remaining))
            for email_path in remaining:
                downloaded.put(email_path)
        else:
            retries = _read_backup_retries(cfg)
            logger.info(
                "[%s] 收尾处理栈中剩余 %d 封邮件（失败上限 %d 次，合计）",
                backup,
                len(remaining),
                retries,
            )
            failures = 0
            for index, email_path in enumerate(remaining):
                try:
                    result = parse_email_headless(email_path, str(output_dir), backup)
                    ok = result.get("result") == 0
                    detail = result.get("message", "")
                except Exception as error:
                    ok = False
                    detail = str(error)
                    logger.error("[%s] parse-email 异常 (%s): %s", backup, Path(email_path).name, error)
                if ok:
                    stats["done"] += 1
                    continue
                failures += 1
                downloaded.put(email_path)
                stats["pushed_back"] += 1
                logger.warning(
                    "[%s] 收尾失败(%d/%d)，邮件写回栈: %s (%s)",
                    backup,
                    failures,
                    retries,
                    Path(email_path).name,
                    detail,
                )
                if failures >= retries:
                    logger.error(
                        "[%s] 收尾失败累计达上限(%d)，停止 backup 模型，剩余 %d 封写回栈",
                        backup,
                        retries,
                        len(remaining) - index - 1,
                    )
                    for pending in remaining[index + 1:]:
                        downloaded.put(pending)
                    break
                delay = _backup_backoff_seconds(failures)
                logger.info("[%s] %ds 后进行下一次 backup 尝试", backup, delay)
                time.sleep(delay)

    leftover = downloaded.qsize()
    message = f"parsed {stats['done']}/{len(all_emails)} emails -> {output_dir}"
    if leftover:
        message += f"; 栈中剩余 {leftover} 封未处理"
    summary = {
        "result": -1 if leftover else 0,
        "message": message,
        "emails": all_emails,
        "output": str(output_dir),
    }
    logger.info(summary["message"])
    return summary


def main():
    parser = argparse.ArgumentParser(
        prog="process-email",
        description="下载指定日期邮件并用 model.available 各起一线程经 parse-email skill 解析，剩余用 model.backup 收尾，结果写入 {output-folder}/<year>。",
    )
    parser.add_argument("date", help="处理日期，格式 YYYY-MM-DD")
    parser.add_argument(
        "-p",
        "--print",
        action="store_true",
        dest="print_log",
        help="同时将日志输出到终端",
    )
    args = parser.parse_args()
    logger.info("=======> 处理邮件: %s", args.date)
    result = run(args.date, args.print_log)
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result["result"] >= 0 else 1


if __name__ == "__main__":
    sys.exit(main())
