"""阶段 1：环境检查。需要先 `docker compose up -d --wait`。"""
import json
import subprocess

import psycopg
import pytest

from mailpilot import config, db


def run(*args):
    return subprocess.run(
        args, cwd=config.ROOT, capture_output=True, text=True, encoding="utf-8"
    )


def test_database_and_pgvector_available():
    with db.connect() as conn:
        version = conn.execute("SHOW server_version").fetchone()[0]
        vector = conn.execute(
            "SELECT 1 FROM pg_available_extensions WHERE name = 'vector'"
        ).fetchone()
    assert version.startswith("17.")
    assert vector


def test_wrong_password_rejected():
    d = config.load()["database"]
    with pytest.raises(psycopg.OperationalError, match="password authentication failed"):
        psycopg.connect(
            host=d["host"], port=d["port"], dbname=d["name"], user=d["user"],
            password="wrong", connect_timeout=5,
        )


def test_container_only_on_localhost_with_memory_limit():
    cid = run("docker", "compose", "ps", "-q", "db").stdout.strip()
    info = json.loads(run("docker", "inspect", cid).stdout)[0]
    bindings = [b for p in info["NetworkSettings"]["Ports"].values() for b in p or []]
    assert bindings and all(b["HostIp"] == "127.0.0.1" for b in bindings)
    assert info["HostConfig"]["Memory"] == 512 * 1024**2


def test_missing_password_gives_clear_error(monkeypatch):
    monkeypatch.delenv("POSTGRES_PASSWORD", raising=False)
    monkeypatch.setattr(config, "dotenv_values", lambda _: {})
    with pytest.raises(RuntimeError, match="POSTGRES_PASSWORD"):
        config.load()


@pytest.mark.parametrize(
    "path",
    [".env", ".env.local", "token.json", "token.enc", "client_secret_123.json",
     "credentials.json", "mailpilot.key", "reports/v1.md", "logs/a.log",
     "data/x", "backups/x.dump", "a.eml"],
)
def test_secrets_and_real_data_ignored(path):
    assert run("git", "check-ignore", "-q", "--no-index", path).returncode == 0


def test_env_example_is_committable_and_empty():
    assert run("git", "check-ignore", "-q", "--no-index", ".env.example").returncode == 1
    text = (config.ROOT / ".env.example").read_text(encoding="utf-8")
    assert "POSTGRES_PASSWORD=\n" in text
