from email.message import Message

from insight_os.research.lib import credentials
from insight_os.research.lib.inbox import decode_header_value, extract_link, message_body_text


def test_extract_link_prefers_verification():
    text = (
        'Click here: <a href="https://akta.pro/confirm/abc123">confirm</a> '
        "and also https://akta.pro/pricing"
    )
    assert extract_link(text) == "https://akta.pro/confirm/abc123"


def test_extract_link_falls_back_to_first_url():
    text = "visit https://example.com/page and https://example.com/other"
    assert extract_link(text) == "https://example.com/page"


def test_extract_link_keeps_query_token():
    text = '<a href="https://app.example.com/verify?token=xyz">Activate</a>'
    assert extract_link(text) == "https://app.example.com/verify?token=xyz"


def test_extract_link_none_when_no_url():
    assert extract_link("no links here") is None


def test_message_body_text_plain():
    message = Message()
    message.set_payload("hello world")
    assert message_body_text(message) == "hello world"


def test_decode_header_value_plain():
    assert decode_header_value("Just a subject") == "Just a subject"


def test_email_credentials_roundtrip(monkeypatch, tmp_path):
    monkeypatch.setenv(credentials.CRED_DIR_ENV, str(tmp_path))

    credentials.set_email_credentials("reader@example.com", "app-password-123")

    creds = credentials.get_email_credentials()
    assert creds["address"] == "reader@example.com"
    assert creds["password"] == "app-password-123"
    assert creds["host"] == "outlook.office365.com"

    # password is encrypted at rest
    raw = (tmp_path / "accounts.json").read_text(encoding="utf-8")
    assert "app-password-123" not in raw
