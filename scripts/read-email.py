#!/usr/bin/env python3
"""Shared mail downloading and MIME serialization helpers."""

import base64
import email
import imaplib
import json
import logging
import os
import re
import sys
from email.header import decode_header
from email.message import Message
from email.utils import parseaddr
from pathlib import Path
from email.utils import parsedate_to_datetime

from config_loader import get_config

OUTPUT_ROOT = Path(get_config()["email"]["outPath"])
LOG_FORMAT = "%(asctime)s %(levelname)s [%(name)s] %(message)s"
DATE_FORMAT = "%Y-%m-%d %H:%M:%S"


def enable_terminal_logging(logger):
    """Add an idempotent terminal handler to a provider logger."""
    if any(getattr(handler, "_email_terminal_handler", False) for handler in logger.handlers):
        return
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(logging.Formatter(LOG_FORMAT, datefmt=DATE_FORMAT))
    handler._email_terminal_handler = True
    logger.addHandler(handler)


def decode_mime(value):
    """Decode an RFC 2047 header into readable text."""
    if not value:
        return ""
    parts = []
    for content, charset in decode_header(value):
        if isinstance(content, bytes):
            try:
                parts.append(content.decode(charset or "utf-8", errors="replace"))
            except LookupError:
                parts.append(content.decode("utf-8", errors="replace"))
        else:
            parts.append(content)
    return "".join(parts)


def safe_filename(value, fallback="unnamed"):
    """Make a header value safe to use as one filename component."""
    value = re.sub(r"[\x00-\x1f\x7f]", "_", value or "")
    value = re.sub(r"[\\/:*?\"<>|]+", "_", value)
    value = re.sub(r"\s+", "_", value).strip(" ._")
    value = re.sub(r"_+", "_", value)
    return value[:180] or fallback


def resolve_token(token_env_name):
    """Read a mail credential from the selected environment variable."""
    token = os.environ.get(token_env_name)
    return token.strip() if token and token.strip() else None


def decode_part_payload(part):
    payload = part.get_payload(decode=True)
    if payload is None:
        raw_payload = part.get_payload()
        return raw_payload if isinstance(raw_payload, str) else ""
    charset = part.get_content_charset() or "utf-8"
    try:
        return payload.decode(charset, errors="replace")
    except (LookupError, UnicodeDecodeError):
        return payload.decode("utf-8", errors="replace")


def extract_message(message: Message, raw_message, email_address="", provider_name=""):
    """Convert one MIME message into JSON-compatible data."""
    sender_header = decode_mime(message.get("From", ""))
    sender_name, sender_email = parseaddr(sender_header)
    subject = decode_mime(message.get("Subject", ""))
    body_parts = []
    attachments = []

    for part in message.walk():
        if part.is_multipart():
            continue
        filename = decode_mime(part.get_filename())
        disposition = (part.get_content_disposition() or "").lower()
        is_attachment = bool(filename) or disposition == "attachment"
        if is_attachment:
            payload = part.get_payload(decode=True) or b""
            attachments.append(
                {
                    "filename": filename or "attachment",
                    "content_type": part.get_content_type(),
                    "size": len(payload),
                    "data_base64": base64.b64encode(payload).decode("ascii"),
                }
            )
            continue
        if part.get_content_type() == "text/plain":
            body_parts.append(decode_part_payload(part))
        elif part.get_content_type() == "text/html" and not body_parts:
            body_parts.append(decode_part_payload(part))

    return {
        "message_id": message.get("Message-ID", "").strip(),
        "date": message.get("Date", "").strip(),
        "sender": sender_email or sender_header,
        "sender_name": sender_name,
        "subject": subject,
        "body": "\n\n".join(body_parts),
        "attachments": attachments,
        "raw_eml_base64": base64.b64encode(raw_message).decode("ascii"),
        "browser_link": _get_browser_link(email_address, message, provider_name),
    }


def unique_path(directory, sender, subject, date_str):
    """
    将包含 RFC 2822 风格的时间字符串转换为毫秒级 Unix 时间戳 (int)。
    兼容带星期/不带星期、附带时区名称 (如 (UTC)) 等格式。
    """
    # 自动解析各种标准的日期字符串并转为 datetime 对象
    dt = parsedate_to_datetime(date_str.strip())
    
    # 转为秒级时间戳
    ts = int(dt.timestamp())

    base = f"{ts}-{safe_filename(sender, 'unknown-sender')}-{safe_filename(subject, 'no-subject')}"
    return directory / f"{base}.json"


def _get_browser_link(email_address, message, provider_name):
    """Generate a browser access link for the email."""
    message_id = message.get("Message-ID", "").strip()
    if not message_id:
        return ""
    
    # Strip < and > from Message-ID
    message_id = message_id.strip('<>')
    
    if provider_name == "Gmail":
        return f"https://mail.google.com/mail/u/0/#inbox/{message_id}"
    elif provider_name == "Yahoo":
        return f"https://mail.yahoo.com/d/react?type=mail&fid={message_id}"
    
    return ""


def decode_modified_utf7(value):
    """Decode an IMAP modified-UTF-7 mailbox name (RFC 3501 5.1.3)."""
    out = []
    i = 0
    while i < len(value):
        ch = value[i]
        if ch != "&":
            out.append(ch)
            i += 1
            continue
        j = value.find("-", i + 1)
        if j == -1:
            out.append(value[i:])
            break
        payload = value[i + 1 : j]
        if payload == "":
            out.append("&")
        else:
            # Modified base64: ',' stands in for standard '/'.
            padded = payload + "=" * (-len(payload) % 4)
            b64 = padded.replace(",", "/")
            raw = __import__("base64").b64decode(b64)
            text = raw.decode("utf-16-be", errors="replace")
            out.append(text)
        i = j + 1
    return "".join(out)


def list_mailboxes(connection, logger, provider_name):
    """Return list of (decoded_name, raw_wire_name, flags_set) for mailboxes."""
    status, data = connection.list()
    if status != "OK":
        logger.info("%s list 失败，仅使用给定文件夹", provider_name)
        return []
    mailboxes = []
    for item in data or []:
        line = item.decode("utf-8", errors="replace") if isinstance(item, bytes) else str(item)
        flags, _, raw = line.partition(' "/" ')
        if not raw:
            flags, _, raw = line.partition(' "/"')
        raw = raw.strip().strip('"')
        if not raw or "\\Noselect" in flags:
            continue
        flag_set = {f.strip().lower() for f in flags.strip("()").split()}
        mailboxes.append((decode_modified_utf7(raw), raw, flag_set))
    return mailboxes


def canonical_mailbox(name):
    """Map well-known decoded Gmail folder names back to stable aliases."""
    if name.lower().startswith("[gmail]/"):
        label = name.split("/", 1)[1]
        table = {
            "所有邮件": "[Gmail]/All Mail",
            "全部邮件": "[Gmail]/All Mail",
            "已删除邮件": "[Gmail]/Trash",
            "垃圾邮件": "[Gmail]/Spam",
            "已发邮件": "[Gmail]/Sent Mail",
            "草稿": "[Gmail]/Drafts",
            "已加星标": "[Gmail]/Starred",
            "重要": "[Gmail]/Important",
        }
        return table.get(label, name)
    return name


def resolve_folder(connection, folder, mailboxes, logger):
    """Return the wire mailbox name to SELECT, resolving decoded/flag aliases.

    `folder` may be a decoded name like "[Gmail]/All Mail" while the wire name
    is modified-UTF-7 encoded; match by decoded name or by the mailbox's flags
    (e.g. the \\All mailbox) so locale (中文/English UI) does not matter.
    """
    if folder == "INBOX":
        return folder
    mailboxes = mailboxes or []
    for decoded, raw, flags in mailboxes:
        if canonical_mailbox(decoded) == folder:
            return raw
    # Fall back to well-known system folders by their IMAP flag.
    wanted = {"\\all": "[Gmail]/All Mail", "\\sent": "[Gmail]/Sent Mail",
              "\\trash": "[Gmail]/Trash", "\\drafts": "[Gmail]/Drafts",
              "\\junk": "[Gmail]/Spam", "\\important": "[Gmail]/Important",
              "\\flagged": "[Gmail]/Starred"}
    for decoded, raw, flags in mailboxes:
        for flag, canonical in wanted.items():
            if flag in flags and canonical == folder:
                return raw
    status, _ = connection.select(quote_mailbox(folder), readonly=True)
    if status == "OK":
        return folder
    logger.info("跳过不可用的邮箱文件夹: %s", folder)
    return None


def read_day(
    email_address,
    target_date,
    imap_host,
    token_env_name,
    logger,
    provider_name,
    folders=None,
):
    """Download messages from one day, searching one or more IMAP folders.

    `folders` defaults to INBOX. Gmail filters with "Skip the Inbox" keep
    messages out of INBOX (e.g. auto-archived to a category such as
    "[Gmail]/Purchases" / 购物), so callers can pass extra mailboxes. Results
    are deduplicated by Message-ID across folders.
    """
    date_text = target_date.isoformat()
    folders = list(folders or ["INBOX"])
    emails = []
    found_emails = 0
    seen_message_ids = set()
    connection = None
    try:
        token = resolve_token(token_env_name)
        if not token:
            raise RuntimeError(
                f"未找到 {email_address} 的 {provider_name} token 环境变量: {token_env_name}"
            )

        logger.info("Reading %s on date %s", email_address, date_text)

        output_dir = (OUTPUT_ROOT / f"{email_address}-{date_text}").resolve()
        output_dir.mkdir(parents=True, exist_ok=True)
        connection = imaplib.IMAP4_SSL(imap_host)
        connection.login(email_address, token)
        # Folder discovery/decoding only matters when a caller asks for
        # mailboxes beyond INBOX (currently only Gmail's All Mail). Providers
        # that stick to INBOX keep the plain single-folder path.
        mailboxes = []
        if any(folder != "INBOX" for folder in folders):
            mailboxes = list_mailboxes(connection, logger, provider_name)
        imap_date = target_date.strftime("%d-%b-%Y")
        for folder in folders:
            wire = resolve_folder(connection, folder, mailboxes, logger)
            if wire is None:
                continue
            status, _ = connection.select(quote_mailbox(wire), readonly=True)
            if status != "OK":
                logger.info("跳过不可用的邮箱文件夹: %s", folder)
                continue

            status, data = connection.uid("search", None, f"ON {imap_date}")
            if status != "OK":
                raise RuntimeError(f"搜索邮件失败 ({folder}): {data!r}")

            message_uids = data[0].split() if data and data[0] else []
            found_emails += len(message_uids)
            logger.info(
                "%s 找到 %d 封邮件，日期: %s",
                folder,
                len(message_uids),
                target_date.isoformat(),
            )
            for message_uid in message_uids:
                status, fetch_data = connection.uid("fetch", message_uid, "(RFC822)")
                if status != "OK":
                    raise RuntimeError(
                        f"读取 UID {message_uid.decode(errors='replace')} 失败 ({folder})"
                    )
                raw_message = next(
                    (item[1] for item in fetch_data if isinstance(item, tuple) and len(item) > 1),
                    None,
                )
                if not raw_message:
                    raise RuntimeError(
                        f"UID {message_uid.decode(errors='replace')} 没有 RFC822 数据 ({folder})"
                    )
                message = email.message_from_bytes(raw_message)
                record = extract_message(message, raw_message, email_address, provider_name)
                message_id = record["message_id"]
                if message_id:
                    if message_id in seen_message_ids:
                        logger.info("跳过重复邮件 (Message-ID 已存在): %s", message_id)
                        continue
                    seen_message_ids.add(message_id)
                path = unique_path(output_dir, record["sender"], record["subject"], record["date"])
                parsed_path = path.with_name(f"parsed-{path.name}")
                if parsed_path.exists():
                    logger.info("文件已经处理，跳过: %s", path)
                    continue
                if  path.exists():
                    logger.info("文件已经存在，跳过重写: %s", path)
                else:
                    path.write_text(
                        json.dumps(record, ensure_ascii=False, indent=2) + "\n",
                        encoding="utf-8",
                    )
                    logger.info("已保存: %s", path)
                path = path.resolve()
                emails.append(str(path))
        return {
            "result": len(emails),
            "message": (
                f"Found {found_emails} email, downloaded {len(emails)} email "
                f"on date {date_text}"
            ),
            "emails": emails,
        }
    except Exception as error:
        message = str(error) or error.__class__.__name__
        logger.error("下载 %s 邮件失败: %s", provider_name, message)
        return {
            "result": -1,
            "message": message,
            "emails": emails,
        }
    finally:
        if connection is not None:
            try:
                connection.close()
            except imaplib.IMAP4.error:
                pass
            try:
                connection.logout()
            except imaplib.IMAP4.error:
                pass
