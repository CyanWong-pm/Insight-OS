import json

from insight_os.research.lib import credentials


def test_generate_password_is_strong():
    pw = credentials.generate_password()
    assert len(pw) >= 20
    # contains letters, digits, and at least one symbol
    assert any(c.isalpha() for c in pw)
    assert any(c.isdigit() for c in pw)
    assert any(c in "!@#$%^&*" for c in pw)


def test_add_and_get_password_roundtrip(monkeypatch, tmp_path):
    monkeypatch.setenv(credentials.CRED_DIR_ENV, str(tmp_path))

    credentials.add_account("acme", password="hunter2!", link="https://acme.com/signup")
    assert credentials.get_password("acme") == "hunter2!"


def test_add_generates_password_when_omitted(monkeypatch, tmp_path):
    monkeypatch.setenv(credentials.CRED_DIR_ENV, str(tmp_path))

    credentials.add_account("acme", link="https://acme.com/signup")
    pw = credentials.get_password("acme")
    assert pw and len(pw) >= 20


def test_list_accounts_hides_secrets(monkeypatch, tmp_path):
    monkeypatch.setenv(credentials.CRED_DIR_ENV, str(tmp_path))

    credentials.add_account("acme", password="secret123!", link="https://acme.com/signup")
    listed = credentials.list_accounts()

    assert len(listed) == 1
    assert listed[0]["product"] == "acme"
    assert listed[0]["link"] == "https://acme.com/signup"
    assert "password_ciphertext" not in listed[0]
    assert "secret123!" not in json.dumps(listed)


def test_password_encrypted_at_rest(monkeypatch, tmp_path):
    monkeypatch.setenv(credentials.CRED_DIR_ENV, str(tmp_path))

    credentials.add_account("acme", password="plaintext-pw")
    raw = (tmp_path / "accounts.json").read_text(encoding="utf-8")

    assert "plaintext-pw" not in raw


def test_upsert_by_product(monkeypatch, tmp_path):
    monkeypatch.setenv(credentials.CRED_DIR_ENV, str(tmp_path))

    credentials.add_account("acme", password="first")
    credentials.add_account("acme", password="second")

    assert credentials.get_password("acme") == "second"
    assert len(credentials.list_accounts()) == 1


def test_new_store_uses_only_local_email_configuration(tmp_path, monkeypatch):
    monkeypatch.setenv(credentials.CRED_DIR_ENV, str(tmp_path))
    assert credentials.default_email() == credentials.os.getenv("INSIGHT_OS_DEFAULT_EMAIL", "").strip()
