import psycopg

from mailpilot import config


def connect(name: str | None = None) -> psycopg.Connection:
    d = config.load()["database"]
    return psycopg.connect(
        host=d["host"],
        port=d["port"],
        dbname=name or d["name"],
        user=d["user"],
        password=d["password"],
        connect_timeout=5,
        autocommit=True,
    )


def create_tables(conn: psycopg.Connection) -> None:
    conn.execute((config.ROOT / "mailpilot" / "schema.sql").read_text(encoding="utf-8"))
