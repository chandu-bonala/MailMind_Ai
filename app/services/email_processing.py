"""Parse Gmail API messages into bounded, normalized email records."""

import base64
import binascii
from datetime import datetime, timezone
from email.header import decode_header, make_header
from email.utils import parsedate_to_datetime
import hashlib
import json
import re
from typing import Any, Iterable
from urllib.parse import urlsplit

from bs4 import BeautifulSoup


MAX_BODY_CHARACTERS = 200_000
MAX_ENCODED_BODY_CHARACTERS = 1_100_000
_DANGEROUS_TAGS = (
    "audio", "base", "button", "canvas", "embed", "form", "iframe", "input",
    "link", "math", "meta", "object", "script", "select", "source", "style",
    "svg", "textarea", "track", "video",
)


def _payload(message_or_payload: dict[str, Any]) -> dict[str, Any]:
    return message_or_payload.get("payload") or message_or_payload


def extract_email_headers(message_or_payload: dict[str, Any]) -> dict[str, str]:
    """Return message headers by lower-case name, joining repeated values."""
    payload = _payload(message_or_payload)
    result: dict[str, str] = {}
    for header in payload.get("headers") or []:
        if not isinstance(header, dict):
            continue
        name = str(header.get("name") or "").strip().lower()
        value = str(header.get("value") or "").strip()
        if value:
            try:
                value = str(make_header(decode_header(value)))
            except (LookupError, UnicodeError, ValueError):
                pass
        if name and value:
            result[name] = f"{result[name]}, {value}" if name in result else value
    return result


def decode_email_content(data: str | bytes | None, charset: str = "utf-8") -> str:
    """Decode Gmail's base64url body data, tolerating malformed and long content."""
    if not isinstance(data, (str, bytes)) or not data:
        return ""
    try:
        encoded = data.encode("ascii") if isinstance(data, str) else data
        if len(encoded) > MAX_ENCODED_BODY_CHARACTERS:
            encoded = encoded[:MAX_ENCODED_BODY_CHARACTERS]
            encoded = encoded[: len(encoded) - (len(encoded) % 4)]
        encoded += b"=" * (-len(encoded) % 4)
        decoded = base64.urlsafe_b64decode(encoded)
    except (UnicodeEncodeError, binascii.Error, ValueError, TypeError):
        return ""
    try:
        text = decoded.decode(charset or "utf-8", errors="replace")
    except LookupError:
        text = decoded.decode("utf-8", errors="replace")
    return text[:MAX_BODY_CHARACTERS]


def clean_html_content(html_content: str) -> str:
    """Remove active content and remote media while preserving text and safe links."""
    if not html_content:
        return ""
    soup = BeautifulSoup(html_content[:MAX_BODY_CHARACTERS], "html.parser")
    for tag in soup(_DANGEROUS_TAGS + ("img", "picture", "source")):
        tag.decompose()

    for tag in soup.find_all(True):
        for attribute in list(tag.attrs):
            value = tag.attrs.get(attribute)
            if attribute.lower().startswith("on") or attribute.lower() in {
                "style", "src", "srcset", "formaction", "action", "srcdoc",
                "poster", "data", "xlink:href",
            }:
                del tag.attrs[attribute]
            elif tag.name == "a" and attribute.lower() == "href":
                url = str(value or "").strip()
                try:
                    scheme = urlsplit(url).scheme.lower()
                except ValueError:
                    scheme = ""
                if scheme not in {"http", "https", "mailto"}:
                    del tag.attrs[attribute]
        if tag.name == "a":
            tag.attrs["rel"] = "noopener noreferrer"
    return str(soup)[:MAX_BODY_CHARACTERS]


def _iter_parts(payload: dict[str, Any], depth: int = 0) -> Iterable[dict[str, Any]]:
    if not isinstance(payload, dict):
        return
    yield payload
    if depth >= 20:
        return
    for part in payload.get("parts") or []:
        yield from _iter_parts(part, depth + 1)


def _part_charset(part: dict[str, Any]) -> str:
    for header in part.get("headers") or []:
        if not isinstance(header, dict):
            continue
        if str(header.get("name", "")).lower() == "content-type":
            match = re.search(r"charset\s*=\s*[\"']?([^;\"']+)", str(header.get("value", "")), re.I)
            if match:
                return match.group(1).strip()
    return "utf-8"


def _safe_non_negative_int(value: Any) -> int:
    try:
        return max(int(value or 0), 0)
    except (TypeError, ValueError, OverflowError):
        return 0


def extract_email_body(payload: dict[str, Any]) -> dict[str, str]:
    """Collect plain text and sanitized HTML from a nested Gmail MIME payload."""
    plain_parts: list[str] = []
    html_parts: list[str] = []
    for part in _iter_parts(payload):
        filename = str(part.get("filename") or "").strip()
        disposition = next(
            (
                str(header.get("value", ""))
                for header in part.get("headers") or []
                if isinstance(header, dict)
                and str(header.get("name", "")).lower() == "content-disposition"
            ),
            "",
        ).lower()
        if filename or disposition.startswith("attachment"):
            continue
        mime_type = str(part.get("mimeType") or "").lower()
        body_data = (part.get("body") or {}).get("data")
        if not body_data or mime_type not in {"text/plain", "text/html"}:
            continue
        decoded = decode_email_content(body_data, _part_charset(part))
        if mime_type == "text/plain" and decoded.strip():
            plain_parts.append(decoded)
        elif mime_type == "text/html" and decoded.strip():
            html_parts.append(clean_html_content(decoded))

    html_content = "\n".join(html_parts)
    plain_text = "\n\n".join(plain_parts).strip()
    if not plain_text and html_content:
        plain_text = BeautifulSoup(html_content, "html.parser").get_text("\n", strip=True)
    return {
        "plain_text": plain_text[:MAX_BODY_CHARACTERS],
        "html_content": html_content[:MAX_BODY_CHARACTERS],
    }


def extract_attachments(payload: dict[str, Any]) -> list[dict[str, Any]]:
    """Return attachment metadata only; attachment bytes are never downloaded."""
    attachments: list[dict[str, Any]] = []
    for part in _iter_parts(payload):
        body = part.get("body") or {}
        filename = str(part.get("filename") or "").strip()
        disposition = next(
            (
                str(header.get("value", ""))
                for header in part.get("headers") or []
                if isinstance(header, dict)
                and str(header.get("name", "")).lower() == "content-disposition"
            ),
            "",
        ).lower()
        attachment_id = str(body.get("attachmentId") or "")
        if not (filename or disposition.startswith("attachment") or attachment_id):
            continue
        try:
            size = max(int(body.get("size") or 0), 0)
        except (TypeError, ValueError):
            size = 0
        attachments.append(
            {
                "filename": filename or "(unnamed attachment)",
                "mime_type": str(part.get("mimeType") or "application/octet-stream"),
                "size": size,
                "attachment_id": attachment_id or None,
                "inline": disposition.startswith("inline"),
            }
        )
    return attachments


def _received_at(internal_date: Any, header_date: str) -> datetime | None:
    if internal_date:
        try:
            return datetime.fromtimestamp(int(internal_date) / 1000, tz=timezone.utc)
        except (TypeError, ValueError, OSError, OverflowError):
            pass
    if header_date:
        try:
            parsed = parsedate_to_datetime(header_date)
            if parsed is None:
                return None
            return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed
        except (TypeError, ValueError, OverflowError):
            pass
    return None


def normalize_email(message: dict[str, Any]) -> dict[str, Any]:
    """Normalize one Gmail API full-format message for storage and analysis."""
    if not isinstance(message, dict):
        raise ValueError("Gmail message payload must be an object.")
    payload = _payload(message)
    headers = extract_email_headers(payload)
    body = extract_email_body(payload)
    gmail_message_id = str(message.get("id") or "")
    labels = [str(label) for label in message.get("labelIds") or []]
    raw_date = headers.get("date", "")
    normalized = {
        "id": gmail_message_id,
        "thread_id": str(message.get("threadId") or ""),
        "rfc_message_id": headers.get("message-id", ""),
        "sender": headers.get("from", "Unknown sender"),
        "recipient": headers.get("to", ""),
        "cc": headers.get("cc", ""),
        "subject": headers.get("subject") or "(No subject)",
        "date": raw_date,
        "received_at": _received_at(message.get("internalDate"), raw_date),
        "snippet": str(message.get("snippet") or "")[:10_000],
        "plain_text": body["plain_text"],
        "html_content": body["html_content"],
        "unread": "UNREAD" in labels,
        "labels": labels,
        "attachments": extract_attachments(payload),
        "size_estimate": _safe_non_negative_int(message.get("sizeEstimate")),
        "gmail_url": f"https://mail.google.com/mail/u/0/#all/{gmail_message_id}",
    }
    digest_fields = {
        key: normalized[key]
        for key in (
            "sender", "recipient", "cc", "subject", "date", "plain_text",
            "html_content", "attachments",
        )
    }
    normalized["content_hash"] = hashlib.sha256(
        json.dumps(digest_fields, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()
    return normalized


def detect_duplicate_email(
    normalized_email: dict[str, Any], existing_message_ids: set[str]
) -> bool:
    """Identify a previously stored Gmail message by its stable Gmail message ID."""
    message_id = str(normalized_email.get("id") or "")
    return bool(message_id and message_id in existing_message_ids)


def process_email(message: dict[str, Any]) -> dict[str, Any]:
    """Validate and normalize a Gmail API message before persistence."""
    normalized = normalize_email(message)
    if not normalized["id"]:
        raise ValueError("Gmail message is missing its message ID.")
    return normalized
