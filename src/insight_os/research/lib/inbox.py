"""Read the shared signup inbox over IMAP to find verification links.

The autonomous signup flow registers a product account, then polls this inbox
for the confirmation email and extracts the activation link — so no human has
to click it.

Uses only the standard library (``imaplib`` + ``email``). Outlook.com settings:
host ``outlook.office365.com``, port 993 (SSL). Modern accounts disable IMAP
basic auth, so this requires an **app password** rather than the account
password.
"""

from __future__ import annotations

import imaplib
import re
import time
from email.header import decode_header
from email.message import Message
from typing import Any

DEFAULT_HOST = "outlook.office365.com"
DEFAULT_PORT = 993
LINK_KEYWORDS = ("confirm", "verify", "activ", "token", "magic", "auth", "signin", "sign-in")


def decode_header_value(value: Any) -> str:
    if value is None:
        return ""
    parts = decode_header(str(value))
    out: list[str] = []
    for text, charset in parts:
        if isinstance(text, bytes):
            out.append(text.decode(charset or "utf-8", errors="replace"))
        else:
            out.append(text)
    return "".join(out)


def extract_link(text: str) -> str | None:
    """Return the most likely verification URL from a message body.

    Prefers URLs whose path contains a confirmation keyword, then falls back to
    the first http(s) URL found. Searches raw text (including ``href="..."``
    attributes); the URL regex itself stops at quotes/brackets/whitespace.
    """
    urls = re.findall(r"https?://[^\s\"'<>)\]]+", text)
    for url in urls:
        if re.search("|".join(LINK_KEYWORDS), url, re.I):
            return url.rstrip(".,;")
    return urls[0].rstrip(".,;") if urls else None


def message_body_text(msg: Message) -> str:
    if msg.is_multipart():
        parts: list[str] = []
        for part in msg.walk():
            content_type = part.get_content_type()
            if content_type not in ("text/plain", "text/html"):
                continue
            payload = part.get_payload(decode=True)
            if payload:
                parts.append(payload.decode(part.get_content_charset() or "utf-8", errors="replace"))
        return "\n".join(parts)
    payload = msg.get_payload(decode=True)
    return payload.decode(msg.get_content_charset() or "utf-8", errors="replace") if payload else ""


class Inbox:
    """IMAP client for the shared signup mailbox."""

    def __init__(
        self,
        address: str,
        password: str,
        *,
        host: str = DEFAULT_HOST,
        port: int = DEFAULT_PORT,
    ) -> None:
        self.address = address
        self.password = password
        self.host = host
        self.port = port

    def _connect(self):
        connection = imaplib.IMAP4_SSL(self.host, self.port)
        connection.login(self.address, self.password)
        connection.select("INBOX")
        return connection

    def wait_for_link(
        self,
        *,
        from_contains: str = "",
        subject_contains: str = "",
        timeout: int = 180,
        interval: int = 8,
        max_scan: int = 20,
    ) -> str | None:
        """Poll the inbox until a verification link appears, or time out."""
        deadline = time.time() + timeout
        while time.time() < deadline:
            link = self._scan(from_contains, subject_contains, max_scan)
            if link:
                return link
            time.sleep(interval)
        return None

    def _scan(self, from_contains: str, subject_contains: str, max_scan: int) -> str | None:
        from email import message_from_bytes

        connection = self._connect()
        try:
            _, data = connection.search(None, "ALL")
            ids = (data[0].split() if data and data[0] else [])[-max_scan:]
            for message_id in reversed(ids):
                _, msg_data = connection.fetch(message_id, "(BODY.PEEK[])")
                if not msg_data or not msg_data[0]:
                    continue
                message = message_from_bytes(msg_data[0][1])
                sender = str(message.get("From", ""))
                subject = decode_header_value(message.get("Subject", ""))
                if from_contains and from_contains.lower() not in sender.lower():
                    continue
                if subject_contains and subject_contains.lower() not in subject.lower():
                    continue
                link = extract_link(message_body_text(message))
                if link:
                    return link
            return None
        finally:
            try:
                connection.logout()
            except Exception:
                pass
