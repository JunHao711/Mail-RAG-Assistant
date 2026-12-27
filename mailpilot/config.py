import os
import tomllib
from pathlib import Path

from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parent.parent


def secret(name: str) -> str | None:
    """环境变量优先，其次 .env。"""
    return os.environ.get(name) or dotenv_values(ROOT / ".env").get(name) or None


def load() -> dict:
    """config.toml + 密码（环境变量优先，其次 .env）。"""
    cfg = tomllib.loads((ROOT / "config.toml").read_text(encoding="utf-8"))
    password = secret("POSTGRES_PASSWORD")
    if not password:
        raise RuntimeError("没有 POSTGRES_PASSWORD：请把 .env.example 复制成 .env 并填写")
    cfg["database"]["password"] = password
    return cfg
