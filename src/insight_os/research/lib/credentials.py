"""Encrypted credential store for product-insight signups.

Insight OS signs up for third-party products to walk through them. Those
accounts live here: product name, links, and email stay human-readable; the
passwords are encrypted at rest with Fernet (AES-128-CBC + HMAC). The Fernet
key is kept in a separate 0600-permission file, generated on first use.

Default location (overridable via ``INSIGHT_OS_CRED_DIR``):

    ~/.config/insight-os/research/accounts.json   # metadata + ciphertext
    ~/.config/insight-os/research/.credkey        # Fernet key (0600)

``cryptography`` is imported lazily so the rest of the package works without it.
"""

from __future__ import annotations

import base64
import json
import os
import secrets
import string
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from insight_os.research.lib.config import CONFIG_DIR

CRED_DIR_ENV = "INSIGHT_OS_CRED_DIR"
DEFAULT_EMAIL = os.environ.get("INSIGHT_OS_DEFAULT_EMAIL", "").strip()
PASSWORD_ALPHABET = string.ascii_letters + string.digits + "!@#$%^&*"
PASSWORD_LENGTH = 20


def _cred_dir() -> Path:
    return Path(os.environ.get(CRED_DIR_ENV, CONFIG_DIR))


def _accounts_file() -> Path:
    return _cred_dir() / "accounts.json"


def _key_file() -> Path:
    return _cred_dir() / ".credkey"


def _load_key() -> str:
    key_file = _key_file()
    if key_file.exists():
        raw = key_file.read_text(encoding="utf-8").strip()
        if raw:
            return raw
    key_file.parent.mkdir(parents=True, exist_ok=True)
    key = base64.urlsafe_b64encode(os.urandom(32)).decode()
    key_file.write_text(key, encoding="utf-8")
    try:
        key_file.chmod(0o600)
    except OSError:
        pass
    return key


def _fernet():
    from cryptography.fernet import Fernet

    return Fernet(_load_key())


def generate_password(length: int = PASSWORD_LENGTH) -> str:
    """Return a strong random password for a new signup."""
    if length < 4:
        raise ValueError("password length must be at least 4")
    required = [
        secrets.choice(string.ascii_lowercase),
        secrets.choice(string.ascii_uppercase),
        secrets.choice(string.digits),
        secrets.choice("!@#$%^&*"),
    ]
    password = required + [secrets.choice(PASSWORD_ALPHABET) for _ in range(length - len(required))]
    secrets.SystemRandom().shuffle(password)
    return "".join(password)


def default_email() -> str:
    data = load_accounts()
    return data.get("default_email") or DEFAULT_EMAIL


def load_accounts() -> dict[str, Any]:
    """Return the raw store, including ciphertext (internal use)."""
    if not _accounts_file().exists():
        return {"default_email": DEFAULT_EMAIL, "accounts": []}
    return json.loads(_accounts_file().read_text(encoding="utf-8"))


def _save_accounts(data: dict[str, Any]) -> None:
    path = _accounts_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    try:
        path.chmod(0o600)
    except OSError:
        pass


def add_account(
    product: str,
    *,
    password: str | None = None,
    email: str | None = None,
    link: str | None = None,
    producthunt: str | None = None,
    notes: str = "",
) -> dict[str, Any]:
    """Add (or upsert) an account. Generates a password when none is given."""
    data = load_accounts()
    email = email or data.get("default_email") or DEFAULT_EMAIL
    password = password or generate_password()
    token = _fernet().encrypt(password.encode()).decode()
    record = {
        "product": product,
        "email": email,
        "link": link or "",
        "producthunt": producthunt or "",
        "password_ciphertext": token,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "notes": notes,
    }
    accounts = [a for a in data.get("accounts", []) if a.get("product") != product]
    accounts.append(record)
    data["accounts"] = accounts
    _save_accounts(data)
    return {k: v for k, v in record.items() if k != "password_ciphertext"}


def get_password(product: str) -> str | None:
    """Decrypt and return the password for a product, or None if absent."""
    for account in load_accounts().get("accounts", []):
        if account.get("product") == product:
            return _fernet().decrypt(account["password_ciphertext"].encode()).decode()
    return None


def list_accounts() -> list[dict[str, Any]]:
    """Return metadata only — never exposes ciphertext or plaintext passwords."""
    return [
        {k: v for k, v in account.items() if k != "password_ciphertext"}
        for account in load_accounts().get("accounts", [])
    ]


def set_email_credentials(
    address: str,
    password: str,
    *,
    host: str = "outlook.office365.com",
    port: int = 993,
) -> None:
    """Store the shared signup inbox credentials (encrypted) for IMAP reading."""
    data = load_accounts()
    data["email_account"] = {
        "address": address,
        "host": host,
        "port": port,
        "password_ciphertext": _fernet().encrypt(password.encode()).decode(),
    }
    _save_accounts(data)


def get_email_credentials() -> dict[str, Any] | None:
    """Return decrypted inbox credentials, or None if not configured."""
    account = load_accounts().get("email_account")
    if not account:
        return None
    password = _fernet().decrypt(account["password_ciphertext"].encode()).decode()
    return {
        "address": account["address"],
        "password": password,
        "host": account.get("host", "outlook.office365.com"),
        "port": account.get("port", 993),
    }
