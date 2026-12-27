"""把 demo/mails.toml 的假邮件放进独立的数据库，走和真邮件一样的同步、清理、切块和 embedding。"""
import base64
import datetime as dt
import tomllib

import psycopg

from mailpilot import config, db, index, llm, sync

FILE = config.ROOT / "demo" / "mails.toml"


def _encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode()


def make_pdf(text: str) -> bytes:
    """最小的一页文字型 PDF，只支援英文。"""
    lines = " ".join(f"({line}) Tj T*" for line in
                     text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)").split("\n"))
    stream = f"BT /F1 12 Tf 16 TL 72 720 Td {lines} ET".encode("ascii")
    objects = [b"<</Type/Catalog/Pages 2 0 R>>", b"<</Type/Pages/Kids[3 0 R]/Count 1>>",
               b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 612 792]/Contents 4 0 R/Resources<</Font<</F1 5 0 R>>>>>>",
               b"<</Length %d>>stream\n%s\nendstream" % (len(stream), stream),
               b"<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>"]
    out, offsets = b"%PDF-1.4\n", []
    for n, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += b"%d 0 obj%s endobj\n" % (n, body)
    table = b"".join(b"%010d 00000 n \n" % o for o in offsets)
    return out + b"xref\n0 6\n0000000000 65535 f \n" + table + b"trailer<</Size 6/Root 1 0 R>>\nstartxref\n%d\n%%%%EOF" % len(out)


class FakeGmail:
    """和 gmail.Gmail 一样的读取方法，内容来自假邮件。"""

    def __init__(self, mails: list[dict]):
        self._mails = {m["id"]: m for m in mails}
        if not all(i.startswith(llm.FAKE_ID) for i in self._mails):
            raise ValueError(f"假邮件的 id 必须以 {llm.FAKE_ID} 开头")

    def profile(self) -> dict:
        return {"historyId": "1"}

    def history(self, start_history_id: str):
        yield {"historyId": "1"}

    def list_ids(self, after_epoch: int, attachments: bool = False):
        return iter([i for i, m in self._mails.items() if not attachments or "pdf_text" in m])

    def message(self, gmail_id: str) -> dict:
        m = self._mails[gmail_id]
        parts = [{"mimeType": "text/plain", "body": {"data": _encode(m["body"].encode())}}]
        if "pdf_text" in m:
            pdf = make_pdf(m["pdf_text"])
            parts.append({"partId": "1", "filename": m["pdf_name"], "mimeType": "application/pdf",
                          "body": {"size": len(pdf), "data": _encode(pdf)}})
        return {"id": gmail_id, "threadId": m["thread"], "internalDate": str(int(m["date"].timestamp() * 1000)),
                "labelIds": ["SENT"] if m.get("sent") else ["INBOX"],
                "payload": {"mimeType": "multipart/mixed", "parts": parts, "headers": [
                    {"name": k, "value": m[k.lower()]} for k in ("From", "To", "Subject")]}}

    def message_labels(self, gmail_id: str) -> list[str]:
        return self.message(gmail_id)["labelIds"]


def connect() -> psycopg.Connection:
    if config.load()["database"]["name"] == llm.DEMO_DB:
        raise sync.SyncError(f"config.toml 的数据库不能叫 {llm.DEMO_DB}，那是假邮件专用的")
    with db.connect("postgres") as admin:
        if not admin.execute("SELECT 1 FROM pg_database WHERE datname = %s", [llm.DEMO_DB]).fetchone():
            admin.execute(f"CREATE DATABASE {llm.DEMO_DB}")
    conn = db.connect(llm.DEMO_DB)
    db.create_tables(conn)
    return conn


def load(conn: psycopg.Connection, embedder) -> dict:
    """清空再重新载入，所以改了 mails.toml 之后可以再执行。"""
    if conn.info.dbname != llm.DEMO_DB:
        raise sync.SyncError("只能把假邮件放进假邮件专用的数据库")
    client = FakeGmail(tomllib.loads(FILE.read_text(encoding="utf-8"))["mail"])
    conn.execute("DELETE FROM emails; DELETE FROM sync_state; DELETE FROM sync_failures")
    years = dt.date.today().year - 2024  # 假邮件从 2025 年开始，以后执行也不会被当成太旧
    result = sync.sync(conn, client, years)
    return {"saved": result["saved"], "failed": result["failed"], **index.update(conn, client, embedder)}
