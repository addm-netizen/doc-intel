"""Readers for EML and MSG emails: headers, body as Markdown, and attachments."""

import mimetypes
import os
import tempfile
from dataclasses import dataclass
from email import message_from_bytes, policy
from email.message import EmailMessage
from typing import Literal

from liteparse import ParsedPage

from .formats import decode_text, html_to_markdown, markdown_pages


@dataclass
class Email:
    subject: str
    sender: str
    to: str
    date: str
    body_markdown: str
    attachments: list[tuple[str, bytes]]


def _fallback_name(content_type: str, index: int) -> str:
    ext = mimetypes.guess_extension(content_type) or ""
    prefix = "image" if content_type.startswith("image/") else "attachment"
    return f"{prefix}-{index}{ext}"


def _text_of(part: EmailMessage) -> str:
    """Decode with the declared charset when it is valid, else detect (never U+FFFD-filled)."""
    raw = part.get_payload(decode=True) or b""
    charset = part.get_content_charset()
    if charset:
        try:
            return raw.decode(charset, errors="strict")
        except (LookupError, UnicodeError):
            pass
    return decode_text(raw)


def _is_attachment(part: EmailMessage) -> bool:
    return bool(
        part.get_filename()
        or part.get("Content-ID")
        or part.get_content_disposition() == "attachment"
    )


def _leaves(part: EmailMessage):
    """Leaf parts; an attached message/rfc822 is a leaf, not descended into."""
    if part.is_multipart() and part.get_content_type() != "message/rfc822":
        for sub in part.iter_parts():
            yield from _leaves(sub)
    else:
        yield part


def _eml(data: bytes) -> Email:
    msg = message_from_bytes(data, policy=policy.default)
    body = msg.get_body(preferencelist=("plain", "html"))
    body_md = ""
    if body is not None:
        text = _text_of(body)
        body_md = html_to_markdown(text) if body.get_content_subtype() == "html" else text
    attachments: list[tuple[str, bytes]] = []
    for part in _leaves(msg):
        if part is body or not _is_attachment(part):
            continue
        if part.get_content_type() == "message/rfc822":
            inner = part.get_payload(0)
            payload = inner.as_bytes() if inner is not None else b""
        else:
            payload = part.get_payload(decode=True) or b""
        name = part.get_filename() or _fallback_name(part.get_content_type(), len(attachments) + 1)
        attachments.append((name, payload))
    return Email(
        subject=str(msg["Subject"] or ""),
        sender=str(msg["From"] or ""),
        to=str(msg["To"] or ""),
        date=str(msg["Date"] or ""),
        body_markdown=body_md,
        attachments=attachments,
    )


def _open_msg(data: bytes):
    import extract_msg

    fd, path = tempfile.mkstemp(suffix=".msg")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        return extract_msg.openMsg(path)
    finally:
        os.unlink(path)


def _msg(data: bytes) -> Email:
    msg = _open_msg(data)
    try:
        body = (getattr(msg, "body", None) or "").strip()
        if not body:
            html = getattr(msg, "htmlBody", None)
            if html:
                body = html_to_markdown(html if isinstance(html, str) else decode_text(html))
        attachments: list[tuple[str, bytes]] = []
        unreadable: list[str] = []
        for att in getattr(msg, "attachments", None) or []:
            name = getattr(att, "longFilename", None) or getattr(att, "shortFilename", None)
            payload = att.data
            if not isinstance(payload, bytes | bytearray):
                # Embedded message: export it as a .msg so it can be expanded later.
                try:
                    payload = payload.exportBytes(allowBadEmbed=True)
                except Exception:
                    unreadable.append(name or f"attachment-{len(attachments) + 1}")
                    continue
                name = name or f"attachment-{len(attachments) + 1}"
                if not name.lower().endswith(".msg"):
                    name += ".msg"
            attachments.append((name or f"attachment-{len(attachments) + 1}", bytes(payload)))
        for name in unreadable:
            body += f"\n\n*(pièce jointe illisible : {name})*"
        body = body.strip()
        return Email(
            subject=str(msg.subject or ""),
            sender=str(msg.sender or ""),
            to=str(msg.to or ""),
            date=str(msg.date or ""),
            body_markdown=body,
            attachments=attachments,
        )
    finally:
        close = getattr(msg, "close", None)
        if close:
            close()


def read_email(data: bytes, kind: Literal["eml", "msg"]) -> Email:
    return _eml(data) if kind == "eml" else _msg(data)


def email_pages(email: Email) -> list[ParsedPage]:
    header = [
        f"**{label} :** {value}"
        for label, value in (("De", email.sender), ("À", email.to), ("Date", email.date))
        if value
    ]
    header.append(f"## {email.subject or '(sans objet)'}")
    markdown = "\n\n".join(["\n\n".join(header), email.body_markdown.strip()]).strip()
    return markdown_pages(markdown)
