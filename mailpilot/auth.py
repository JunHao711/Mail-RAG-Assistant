"""Gmail OAuth：v2 起申请 gmail.modify（v1 的只读授权仍可用来同步）。token 加密存放，key 放在 repo 外。"""
import json
import os
import subprocess
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken
from google.auth.exceptions import RefreshError
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow

from mailpilot import config

READONLY = "https://www.googleapis.com/auth/gmail.readonly"
MODIFY = "https://www.googleapis.com/auth/gmail.modify"
SCOPES = [MODIFY]

SECRET_DIR = Path.home() / ".mail-pilot"
CLIENT_FILE = SECRET_DIR / "client_secret.json"
KEY_FILE = SECRET_DIR / "token.key"
TOKEN_FILE = config.ROOT / "data" / "token.enc"


class AuthError(RuntimeError):
    """讯息可以直接给使用者看，不含任何密钥。"""


def _restrict(path: Path) -> None:
    """只让目前的使用者读写（Windows 用 ACL，其他系统用 700/600）。"""
    if os.name == "nt":
        rights = "(OI)(CI)F" if path.is_dir() else "F"
        subprocess.run(
            ["icacls", str(path), "/inheritance:r", "/grant:r",
             f"{os.environ['USERNAME']}:{rights}"],
            check=True, capture_output=True,
        )
    else:
        path.chmod(0o700 if path.is_dir() else 0o600)


def _prepare_secret_dir() -> None:
    SECRET_DIR.mkdir(exist_ok=True)
    _restrict(SECRET_DIR)


def cipher() -> Fernet:
    """token 和备份共用的加密 key；第一次使用时产生。"""
    if not KEY_FILE.exists():
        _prepare_secret_dir()
        KEY_FILE.touch(mode=0o600)
        _restrict(KEY_FILE)  # 先锁权限，再写入 key
        KEY_FILE.write_bytes(Fernet.generate_key())
    return Fernet(KEY_FILE.read_bytes())


def _save(creds: Credentials) -> None:
    TOKEN_FILE.parent.mkdir(exist_ok=True)
    encrypted = cipher().encrypt(creds.to_json().encode())
    tmp = TOKEN_FILE.with_suffix(".tmp.enc")
    tmp.write_bytes(encrypted)
    tmp.replace(TOKEN_FILE)


def login() -> None:
    """打开浏览器授权。拿到的权限不是刚好 gmail.modify 就不保存。"""
    _prepare_secret_dir()
    if not CLIENT_FILE.exists():
        raise AuthError(f"找不到 OAuth client 档案，请把下载的 JSON 放到：{CLIENT_FILE}")
    _restrict(CLIENT_FILE)
    flow = InstalledAppFlow.from_client_secrets_file(str(CLIENT_FILE), SCOPES)
    try:
        creds = flow.run_local_server(port=0, prompt="consent", timeout_seconds=300)
    except Exception as e:  # 取消、逾时、scope 不符（oauthlib 会 raise Warning）
        raise AuthError(f"授权没有完成（{type(e).__name__}），没有保存任何 token") from e
    if set(creds.granted_scopes or []) != set(SCOPES):
        raise AuthError("拿到的权限不是刚好 gmail.modify，没有保存 token")
    if not creds.refresh_token:
        raise AuthError("Google 没有给 refresh token，没有保存，请重试")
    _save(creds)


def load() -> Credentials:
    """读取已保存的授权并更新 access token。"""
    if not TOKEN_FILE.exists() or not KEY_FILE.exists():
        raise AuthError("还没授权，请执行：uv run python -m mailpilot auth")
    try:
        info = json.loads(Fernet(KEY_FILE.read_bytes()).decrypt(TOKEN_FILE.read_bytes()))
    except (InvalidToken, ValueError) as e:
        raise AuthError("token 解不开（key 不对或档案损坏），请重新授权") from e
    creds = Credentials.from_authorized_user_info(info)
    if not set(creds.scopes or []) <= {READONLY, MODIFY}:
        raise AuthError("保存的授权范围不对，请重新授权：uv run python -m mailpilot auth")
    if not creds.valid:
        try:
            creds.refresh(Request())
        except RefreshError as e:
            if e.retryable:
                raise
            raise AuthError("OAuth 授权已失效，请重新授权：uv run python -m mailpilot auth") from e
    return creds
