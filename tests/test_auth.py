"""阶段 2：授权。全部用假 token，不连 Google。"""
import datetime as dt
import os
import subprocess

import pytest
from google.auth.exceptions import RefreshError
from google.oauth2.credentials import Credentials

from mailpilot import auth, config

READONLY = "https://www.googleapis.com/auth/gmail.readonly"
MODIFY = "https://www.googleapis.com/auth/gmail.modify"


def fake_creds(granted=(MODIFY,), scopes=(MODIFY,), refresh_token="fake-refresh", expired=False):
    delta = dt.timedelta(hours=-1 if expired else 1)
    return Credentials(
        token="fake-access", refresh_token=refresh_token,
        token_uri="https://oauth2.googleapis.com/token",
        client_id="fake-id", client_secret="fake-client-secret",
        scopes=list(scopes), granted_scopes=list(granted),
        expiry=dt.datetime.now(dt.timezone.utc).replace(tzinfo=None) + delta,
    )


@pytest.fixture(autouse=True)
def paths(tmp_path, monkeypatch):
    secret = tmp_path / "secret"
    monkeypatch.setattr(auth, "SECRET_DIR", secret)
    monkeypatch.setattr(auth, "CLIENT_FILE", secret / "client_secret.json")
    monkeypatch.setattr(auth, "KEY_FILE", secret / "token.key")
    monkeypatch.setattr(auth, "TOKEN_FILE", tmp_path / "data" / "token.enc")


@pytest.fixture
def google(monkeypatch):
    """假的 Google 授权流程；result 可以是 creds 或 exception。"""
    auth.SECRET_DIR.mkdir()
    auth.CLIENT_FILE.write_text("{}")
    state = {"result": fake_creds(), "scopes": None}

    class Flow:
        def run_local_server(self, **_):
            if isinstance(state["result"], BaseException):
                raise state["result"]
            return state["result"]

    def factory(_path, scopes):
        state["scopes"] = scopes
        return Flow()

    monkeypatch.setattr(auth.InstalledAppFlow, "from_client_secrets_file", factory)
    return state


def test_only_modify_requested_and_roundtrip(google):
    auth.login()
    assert google["scopes"] == [MODIFY]
    creds = auth.load()
    assert creds.refresh_token == "fake-refresh" and creds.scopes == [MODIFY]


def test_old_readonly_token_still_works_but_wider_scope_is_refused(google):
    auth.SECRET_DIR.mkdir(exist_ok=True)
    auth._save(fake_creds(scopes=[READONLY]))
    assert auth.load().scopes == [READONLY]
    auth._save(fake_creds(scopes=["https://mail.google.com/"]))
    with pytest.raises(auth.AuthError, match="范围不对"):
        auth.load()


def test_token_file_has_no_plaintext(google):
    auth.login()
    blob = auth.TOKEN_FILE.read_bytes()
    for secret in (b"fake-refresh", b"fake-access", b"fake-client-secret"):
        assert secret not in blob


@pytest.mark.parametrize(
    "result",
    [fake_creds(granted=[READONLY, MODIFY]), fake_creds(granted=[READONLY]), fake_creds(granted=[]),
     fake_creds(refresh_token=None), Warning("Scope has changed")],
)
def test_bad_authorization_is_not_saved(google, result):
    google["result"] = result
    with pytest.raises(auth.AuthError):
        auth.login()
    assert not auth.TOKEN_FILE.exists()


def test_missing_client_file_says_where_to_put_it():
    with pytest.raises(auth.AuthError, match="client_secret.json"):
        auth.login()


def test_not_authorized_yet():
    with pytest.raises(auth.AuthError, match="还没授权"):
        auth.load()


def test_wrong_key_rejected(google):
    auth.login()
    auth.KEY_FILE.write_bytes(auth.Fernet.generate_key())
    with pytest.raises(auth.AuthError, match="解不开"):
        auth.load()


def test_revoked_token_asks_to_reauthorize(google, monkeypatch):
    google["result"] = fake_creds(expired=True)
    auth.login()

    def revoked(self, request):
        raise RefreshError("invalid_grant", retryable=False)

    monkeypatch.setattr(Credentials, "refresh", revoked)
    with pytest.raises(auth.AuthError, match="重新授权"):
        auth.load()


def test_only_current_user_can_read_secrets(google):
    auth.login()
    for path in (auth.SECRET_DIR, auth.CLIENT_FILE, auth.KEY_FILE):
        if os.name == "nt":
            out = subprocess.run(
                ["icacls", str(path)], capture_output=True, text=True, errors="replace"
            ).stdout
            entries = [line for line in out.splitlines() if ":(" in line]
            assert len(entries) == 1 and os.environ["USERNAME"].lower() in entries[0].lower()
        else:
            assert path.stat().st_mode & 0o077 == 0


def test_real_secret_dir_is_outside_repo():
    from pathlib import Path
    assert config.ROOT not in (Path.home() / ".mail-pilot").parents
