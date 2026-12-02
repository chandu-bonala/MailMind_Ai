import base64

import pytest

from app.services.email_processing import (
    MAX_BODY_CHARACTERS,
    clean_html_content,
    decode_email_content,
    detect_duplicate_email,
    extract_attachments,
    extract_email_body,
    extract_email_headers,
    process_email,
)


def encode_body(value: str, charset: str = "utf-8") -> str:
    return base64.urlsafe_b64encode(value.encode(charset)).decode("ascii").rstrip("=")


def test_extracts_plain_text_and_case_insensitive_headers():
    payload = {
        "headers": [
            {"name": "From", "value": "Recruiter <jobs@example.com>"},
            {"name": "Subject", "value": "Interview invitation"},
            {"name": "SUBJECT", "value": "Round two"},
        ],
        "mimeType": "text/plain",
        "body": {"data": encode_body("Please reply by Friday.")},
    }

    headers = extract_email_headers(payload)
    body = extract_email_body(payload)

    assert headers["from"] == "Recruiter <jobs@example.com>"
    assert headers["subject"] == "Interview invitation, Round two"
    assert body["plain_text"] == "Please reply by Friday."
    assert body["html_content"] == ""


def test_html_only_body_is_cleaned_and_keeps_safe_links():
    payload = {
        "mimeType": "text/html",
        "body": {
            "data": encode_body(
                '<html><script>alert(1)</script><p onclick="evil()">Interview on Dec 3</p>'
                '<a href="https://example.com/interview">Join</a>'
                '<a href="javascript:alert(1)">unsafe</a><img src="https://tracker.invalid/pixel">'
            )
        },
    }

    body = extract_email_body(payload)

    assert "Interview on Dec 3" in body["plain_text"]
    assert "<script" not in body["html_content"]
    assert "onclick" not in body["html_content"]
    assert "https://example.com/interview" in body["html_content"]
    assert "javascript:" not in body["html_content"]
    assert "tracker.invalid" not in body["html_content"]


def test_multipart_email_collects_plain_and_html_alternatives():
    payload = {
        "mimeType": "multipart/alternative",
        "parts": [
            {"mimeType": "text/plain", "body": {"data": encode_body("Plain version")}},
            {"mimeType": "text/html", "body": {"data": encode_body("<p>HTML version</p>")}},
        ],
    }

    body = extract_email_body(payload)

    assert body["plain_text"] == "Plain version"
    assert "HTML version" in body["html_content"]


def test_attachment_metadata_is_extracted_without_decoding_attachment_bytes():
    payload = {
        "mimeType": "multipart/mixed",
        "parts": [
            {
                "mimeType": "application/pdf",
                "filename": "offer.pdf",
                "headers": [{"name": "Content-Disposition", "value": "attachment; filename=offer.pdf"}],
                "body": {"attachmentId": "attachment-1", "size": "2048"},
            }
        ],
    }

    attachments = extract_attachments(payload)
    body = extract_email_body(payload)

    assert attachments == [
        {
            "filename": "offer.pdf",
            "mime_type": "application/pdf",
            "size": 2048,
            "attachment_id": "attachment-1",
            "inline": False,
        }
    ]
    assert body == {"plain_text": "", "html_content": ""}


def test_empty_subject_and_malformed_message_are_handled():
    normalized = process_email({"id": "message-1", "payload": {"headers": [], "body": {}}})

    assert normalized["subject"] == "(No subject)"
    assert normalized["plain_text"] == ""
    assert normalized["received_at"] is None
    with pytest.raises(ValueError, match="message ID"):
        process_email({"payload": {}})
    assert decode_email_content(["not", "encoded"]) == ""


def test_large_content_is_bounded():
    decoded = decode_email_content(encode_body("x" * (MAX_BODY_CHARACTERS + 500)))

    assert len(decoded) == MAX_BODY_CHARACTERS


def test_unicode_headers_and_body_are_preserved():
    payload = {
        "headers": [{"name": "Subject", "value": "=?utf-8?b?8J+YgOKckw==?="}],
        "mimeType": "text/plain",
        "body": {"data": encode_body("नमस्ते — café")},
    }

    assert extract_email_headers(payload)["subject"] == "😀✓"
    assert extract_email_body(payload)["plain_text"] == "नमस्ते — café"


def test_duplicate_detection_uses_gmail_message_id():
    normalized = process_email({"id": "gmail-id", "payload": {}})

    assert detect_duplicate_email(normalized, {"gmail-id"})
    assert not detect_duplicate_email(normalized, set())


def test_html_cleaner_tolerates_empty_and_malformed_markup():
    assert clean_html_content("") == ""
    cleaned = clean_html_content("<p>Broken <b>message</p><script>bad()</script>")
    assert "Broken" in cleaned
    assert "bad()" not in cleaned
