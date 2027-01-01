"""v3：把信和 PDF 切成小段并算向量，给搜索用。全部在本机，每一步都可以中断后续跑。"""
import base64
import re
import unicodedata
from collections import Counter
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from email.utils import parseaddr

import psycopg

from mailpilot import clean, config, embed, pdf
from mailpilot.gmail import Gmail, GmailError, NotFound
from mailpilot.log import log
from mailpilot.sync import MAX_CONSECUTIVE_API_FAILURES, SyncError

WORKERS, THREADS = 4, 4
BATCH = 64
MAX_TITLE = 100  # 放在每段前面的「寄件人 标题」最多几个字，确保加上 400 tokens 不会超过模型上限
HAN = "\u3400-\u9fff"
QUOTED = "[Older message quoted below this email, written by someone else at an earlier time]"


def normalize(text: str) -> str:
    """关键字比对用：小写、标点变空格、中英之间隔开。前后各留一个空格，" abc" 就能找到 abc 开头的词。"""
    text = unicodedata.normalize("NFKC", text).lower()
    text = re.sub(rf"([{HAN}]+)", r" \1 ", text)
    return " " + re.sub(r"[\W_]+", " ", text).strip() + " "


def title(sender: str, subject: str) -> str:
    name, address = parseaddr(sender)
    return f"{name or address}　{subject}"[:MAX_TITLE]


def split(text: str, spans: list[tuple[int, int]], size: int, overlap: int) -> list[str]:
    """按 token 数切，相邻两段重叠。没有内容也回传一段，这样只有标题的信也找得到。"""
    pieces = []
    for start in range(0, max(1, len(spans) - overlap), size - overlap):
        part = spans[start:start + size]
        pieces.append(text[part[0][0]:part[-1][1]].strip() if part else "")
    return pieces


def _add(conn: psycopg.Connection, embedder, gmail_id: str, attachment_id: int | None, heading: str,
         text: str, first: int = 0, note: str = "") -> None:
    c = config.load()["chunks"]
    with conn.cursor() as cur:
        cur.executemany(
            """INSERT INTO chunks (gmail_id, attachment_id, position, content, search_text)
               VALUES (%s, %s, %s, %s, %s)""",
            [(gmail_id, attachment_id, i, note + piece, normalize(f"{heading}\n{piece}"))
             for i, piece in enumerate(split(text, embedder.spans(text), c["size"], c["overlap"]), first)])


def add_mail(conn: psycopg.Connection, embedder) -> int:
    """还没切的信。"""
    ids = [r[0] for r in conn.execute(
        """SELECT gmail_id FROM emails e WHERE body_clean IS NOT NULL AND NOT EXISTS
           (SELECT 1 FROM chunks c WHERE c.gmail_id = e.gmail_id AND c.attachment_id IS NULL)""")]
    for start in range(0, len(ids), BATCH):
        with conn.transaction():
            for gmail_id, sender, subject, body in conn.execute(
                    "SELECT gmail_id, sender, subject, body_clean FROM emails WHERE gmail_id = ANY(%s)",
                    [ids[start:start + BATCH]]).fetchall():
                _add(conn, embedder, gmail_id, None, title(sender, subject), body)
    return len(ids)


def add_quoted(conn: psycopg.Connection, embedder) -> int:
    """reply 下面附带的旧对话：inbox 其他信里没有的才切块。在 add_mail 之后做。回传有几封信多了内容。"""
    todo = conn.execute("""SELECT gmail_id, sender, subject, body_text FROM emails
                           WHERE body_quoted IS NULL AND body_clean IS NOT NULL ORDER BY date, gmail_id""").fetchall()
    if not todo:
        return 0
    known = {flat for own, old in conn.execute("SELECT body_clean, coalesce(body_quoted, '') FROM emails WHERE body_clean IS NOT NULL")
             for text in (own, old) for _, flat in clean.paragraphs(text)}
    added = 0
    for start in range(0, len(todo), BATCH):
        with conn.transaction():
            for gmail_id, sender, subject, body in todo[start:start + BATCH]:
                text = clean.quoted(body, subject, known)
                conn.execute("UPDATE emails SET body_quoted = %s WHERE gmail_id = %s", [text, gmail_id])
                if text:
                    first = conn.execute("SELECT count(*) FROM chunks WHERE gmail_id = %s AND attachment_id IS NULL",
                                         [gmail_id]).fetchone()[0]
                    _add(conn, embedder, gmail_id, None, title(sender, subject), text, first, QUOTED + "\n")
                    added += 1
    return added


def _files(part: dict) -> Iterator[dict]:
    if part.get("filename"):
        yield part
    for child in part.get("parts", []):
        yield from _files(child)


def _read_file(gmail: Gmail, gmail_id: str, part: dict) -> tuple[str, str | None]:
    if part.get("mimeType", "").lower() != "application/pdf" and not part["filename"].lower().endswith(".pdf"):
        return "", "not_pdf"
    body = part.get("body", {})
    if body.get("size", 0) > pdf.MAX_BYTES:  # 先看大小，不下载
        return "", "too_big"
    data = body.get("data") or gmail.attachment(gmail_id, body["attachmentId"])
    return pdf.extract(base64.urlsafe_b64decode(data + "=" * (-len(data) % 4)))


def add_attachments(conn: psycopg.Connection, gmail: Gmail, embedder, progress=lambda n, total: None) -> Counter:
    """有附件、还没看过的信。单封失败就跳过，下次再试；连续失败才停。"""
    start = conn.execute("SELECT sync_start_date FROM sync_state").fetchone()[0]
    listed = list(gmail.list_ids(int(start.timestamp()), attachments=True))
    todo = conn.execute(
        """SELECT gmail_id, sender, subject FROM emails e WHERE gmail_id = ANY(%s)
           AND NOT EXISTS (SELECT 1 FROM attachments a WHERE a.gmail_id = e.gmail_id)""", [listed]).fetchall()
    result: Counter = Counter()
    failures = 0
    for n, (gmail_id, sender, subject) in enumerate(todo, 1):
        try:
            parts = list(_files(gmail.message(gmail_id)["payload"]))
            files = [(p.get("partId", ""), p["filename"].replace("\x00", ""), *_read_file(gmail, gmail_id, p))
                     for p in parts] or [("", "", "", "no_file")]
        except NotFound:
            result["gone"] += 1
            continue
        except (GmailError, KeyError, ValueError) as e:
            log.warning("attachment failed id=%s error=%s", gmail_id, type(e).__name__)
            result["failed"] += 1
            failures += isinstance(e, GmailError)
            if failures == MAX_CONSECUTIVE_API_FAILURES:
                raise SyncError(f"{e}。连续 {failures} 次失败，已停止；再执行一次会接着跑") from e
            continue
        failures = 0
        with conn.transaction():
            for part_id, filename, text, reason in files:
                attachment_id = conn.execute(
                    """INSERT INTO attachments (gmail_id, part_id, filename, status, skip_reason)
                       VALUES (%s, %s, %s, %s, %s) RETURNING id""",
                    [gmail_id, part_id, filename, "skipped" if reason else "read", reason]).fetchone()[0]
                if not reason:
                    _add(conn, embedder, gmail_id, attachment_id, title(sender, f"{filename} {subject}"), text)
                result[reason or "read"] += 1
        progress(n, len(todo))
    return result


def fill_embeddings(conn: psycopg.Connection, embedder, progress=lambda n, total: None) -> int:
    """还没有向量、或用旧模型算的段。每批存一次。"""
    ids = [r[0] for r in conn.execute(
        """SELECT id FROM chunks WHERE embedding IS NULL OR embedding_model IS DISTINCT FROM %s
           ORDER BY id""", [embed.MODEL_ID])]
    with ThreadPoolExecutor(WORKERS) as pool:
        for start in range(0, len(ids), BATCH):
            rows = conn.execute(
                """SELECT c.id, e.sender, concat_ws(' ', a.filename, e.subject), c.content
                   FROM chunks c JOIN emails e USING (gmail_id) LEFT JOIN attachments a ON a.id = c.attachment_id
                   WHERE c.id = ANY(%s)""", [ids[start:start + BATCH]]).fetchall()
            vectors = pool.map(lambda r: embedder.passage(f"{title(r[1], r[2])}\n{r[3]}"), rows)
            with conn.transaction(), conn.cursor() as cur:
                cur.executemany("UPDATE chunks SET embedding = %s::vector, embedding_model = %s WHERE id = %s",
                                [(str(v.tolist()), embed.MODEL_ID, r[0]) for v, r in zip(vectors, rows)])
            progress(min(start + BATCH, len(ids)), len(ids))
    return len(ids)


def update(conn: psycopg.Connection, gmail: Gmail, embedder=None, progress=lambda n, total: None) -> dict:
    embedder = embedder or embed.Embedder(threads=THREADS)
    mails = add_mail(conn, embedder)
    add_quoted(conn, embedder)
    files = add_attachments(conn, gmail, embedder, progress)
    chunks = fill_embeddings(conn, embedder, progress)
    log.info("index mails=%d files=%s chunks=%d", mails, dict(files), chunks)
    return {"mails": mails, "files": files, "chunks": chunks}
