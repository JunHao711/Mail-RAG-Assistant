import os
import tomllib
from pathlib import Path

from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parent.parent


class SetupError(RuntimeError):
    """还没装好。讯息可以直接给使用者看。"""


def secret(name: str) -> str | None:
    """环境变量优先，其次 .env。"""
    return os.environ.get(name) or dotenv_values(ROOT / ".env").get(name) or None


def load() -> dict:
    """config.toml + 密码（环境变量优先，其次 .env）。"""
    cfg = tomllib.loads((ROOT / "config.toml").read_text(encoding="utf-8"))
    password = secret("POSTGRES_PASSWORD")
    if not password:
        raise SetupError("没有 POSTGRES_PASSWORD：请把 .env.example 复制成 .env 并填写")
    cfg["database"]["password"] = password
    cfg["database"]["port"] = int(secret("MAILPILOT_PORT") or cfg["database"]["port"])  # compose.yaml 也读同一个
    return cfg
