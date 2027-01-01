"""v3：切块、读附件、搜索。假邮件 + 测试数据库。"""
import base64
import datetime as dt
import io

import numpy as np
import pytest
from pypdf import PdfWriter

from mailpilot import clean, index, ollama, pdf, search, translate
from mailpilot.gmail import GmailError
from mailpilot.sync import SyncError
from test_labeling import add


class Embedder:
    """每个字一个 token；向量只看有没有 cat / dog。"""

    def spans(self, text):
        return [(i, i + 1) for i in range(len(text))]

    def query(self, text):
        v = np.full(384, 0.01, dtype=np.float32)
        v[0], v[1] = "cat" in text, "dog" in text
        return v

    passage = query


def make_pdf(text="", pages=1, password=None):
    """最小的文字型 PDF。"""
    if text:
        stream = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode()
        objects = [b"<</Type/Catalog/Pages 2 0 R>>", b"<</Type/Pages/Kids[3 0 R]/Count 1>>",
                   b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 612 792]/Contents 4 0 R"
                   b"/Resources<</Font<</F1 5 0 R>>>>>>",
                   b"<</Length %d>>stream\n%s\nendstream" % (len(stream), stream),
                   b"<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>"]
        out, offsets = b"%PDF-1.4\n", []
        for i, o in enumerate(objects, 1):
            offsets.append(len(out))
            out += b"%d 0 obj%s endobj\n" % (i, o)
        xref = len(out)
        out += b"xref\n0 6\n0000000000 65535 f \n" + b"".join(b"%010d 00000 n \n" % o for o in offsets)
        return out + b"trailer<</Size 6/Root 1 0 R>>\nstartxref\n%d\n%%%%EOF" % xref
    writer = PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(100, 100)
    if password:
        writer.encrypt(password, algorithm="AES-256")
    buffer = io.BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


class FakeGmail:
    def __init__(self, files):
        self.files, self.downloads, self.errors = files, 0, {}

    def list_ids(self, after, attachments=False):
        assert attachments
        return iter([*self.files, "not-stored"])

    def message(self, gmail_id):
        if gmail_id in self.errors:
            raise self.errors[gmail_id]
        return {"payload": {"filename": "", "parts": [
            {"partId": str(i), "filename": name, "mimeType": "application/octet-stream",
             "body": {"size": len(data), "attachmentId": f"{gmail_id}/{i}"}}
            for i, (name, data) in enumerate(self.files[gmail_id])]}}

    def attachment(self, gmail_id, attachment_id):
        self.downloads += 1
        return base64.urlsafe_b64encode(self.files[gmail_id][int(attachment_id.split("/")[1])][1]).decode().rstrip("=")


@pytest.fixture
def box(conn):
    conn.execute("INSERT INTO sync_state (sync_start_date, last_history_id) VALUES (now(), '1')")
    return conn


def ready(conn, files=None):
    conn.execute("UPDATE emails SET body_clean = body_text")
    return index.update(conn, FakeGmail(files or {}), Embedder())


def mail(conn, thread, sender, subject, body, days=0):
    add(conn, thread, sender, subject)
    conn.execute("UPDATE emails SET body_text = %s, date = %s WHERE thread_id = %s",
                 [body, dt.datetime(2026, 6, 15, tzinfo=dt.UTC) - dt.timedelta(days=days), thread])


def found(conn, question, **filters):
    return [h.thread_id for h in search.search(conn, Embedder(), question, search.Filters(**filters))]


def test_split_overlaps_and_covers_everything():
    text = "".join(chr(0x4E00 + i) for i in range(1000))
    pieces = index.split(text, [(i, i + 1) for i in range(1000)], 400, 50)
    assert [len(p) for p in pieces] == [400, 400, 300]
    assert pieces[0][-50:] == pieces[1][:50] and pieces[0] + pieces[1][50:] + pieces[2][50:] == text
    assert index.split("", [], 400, 50) == [""]
    assert len(index.split(text[:400], [(i, i + 1) for i in range(400)], 400, 50)) == 1


def test_update_is_repeatable_and_chunks_go_with_the_mail(box):
    mail(box, "a", "A <a@x.example>", "cat", "x" * 900)
    assert ready(box)["chunks"] == 3
    assert ready(box) == {"mails": 0, "files": {}, "chunks": 0}
    box.execute("DELETE FROM emails")
    assert box.execute("SELECT count(*) FROM chunks").fetchone()[0] == 0


def test_interrupted_embedding_continues(box):
    mail(box, "a", "A <a@x.example>", "cat", "x")
    ready(box)
    box.execute("UPDATE chunks SET embedding_model = 'old'")
    assert ready(box)["chunks"] == 1


def test_attachments_are_read_or_skipped_with_a_reason(box):
    for t in "abc":
        mail(box, t, "A <a@x.example>", "files", "see attached")
    text = "The policy expires on 3 March 2027, cat"
    files = {"a-0": [("policy.pdf", make_pdf(text)), ("scan.pdf", make_pdf()), ("long.PDF", make_pdf(pages=21)),
                     ("locked.pdf", make_pdf(password="x")), ("bad.pdf", b"not a pdf"), ("cv.docx", b"x")],
             "b-0": []}
    gmail = FakeGmail(files)
    box.execute("UPDATE emails SET body_clean = body_text")
    index.update(box, gmail, Embedder())
    assert dict(box.execute("SELECT filename, coalesce(skip_reason, status) FROM attachments").fetchall()) == {
        "policy.pdf": "read", "scan.pdf": "no_text", "long.PDF": "too_many_pages", "locked.pdf": "password",
        "bad.pdf": "broken", "cv.docx": "not_pdf", "": "no_file"}
    assert gmail.downloads == 5  # Word 不下载
    index.update(box, gmail, Embedder())
    assert gmail.downloads == 5  # 看过的不再下载
    hit = search.search(box, Embedder(), "policy expires")[0]
    assert (hit.filename, hit.content) == ("policy.pdf", text)


def test_big_pdf_is_not_downloaded(box, monkeypatch):
    monkeypatch.setattr(pdf, "MAX_BYTES", 10)
    mail(box, "a", "A <a@x.example>", "files", "x")
    gmail = FakeGmail({"a-0": [("big.pdf", b"x" * 11)]})
    index.add_attachments(box, gmail, Embedder())
    assert gmail.downloads == 0
    assert box.execute("SELECT skip_reason FROM attachments").fetchone()[0] == "too_big"


def test_failed_attachment_is_retried_and_three_failures_stop(box):
    for t in "abc":
        mail(box, t, "A <a@x.example>", "files", "x")
    gmail = FakeGmail({f"{t}-0": [] for t in "abc"})
    gmail.errors = {"a-0": GmailError(500, "x")}
    assert index.add_attachments(box, gmail, Embedder()) == {"failed": 1, "no_file": 2}
    gmail.errors = {}
    assert index.add_attachments(box, gmail, Embedder()) == {"no_file": 1}
    box.execute("DELETE FROM attachments")
    gmail.errors = {f"{t}-0": GmailError(500, "x") for t in "abc"}
    with pytest.raises(SyncError):
        index.add_attachments(box, gmail, Embedder())


def test_terms_and_normalize():
    assert search.terms("What is my Invoice INV-203 保险几时到期?") == [
        " invoice", " inv", " 203", "保险", "险几", "时到", "到期"]
    assert index.normalize("你的Invoice，No.5") == " 你的 invoice no 5 "


def test_finds_by_meaning_and_by_word(box):
    mail(box, "meaning", "A <a@x.example>", "pets", "a cat")
    mail(box, "word", "B <b@x.example>", "保险", "你的保险到期日是三月")
    for i in range(5):
        mail(box, f"other{i}", "C <c@x.example>", "hello", f"nothing {i}")
    ready(box)
    assert found(box, "cat")[0] == "meaning"
    assert found(box, "保险几时到期")[0] == "word"


def test_filters(box):
    mail(box, "new", "Bank <b@bank.example>", "cat", "one")
    mail(box, "old", "Shop <s@shop.example>", "cat", "two", days=40)
    mail(box, "sent", "Me <me@x.example>", "cat", "three")
    box.execute("UPDATE emails SET is_sent = true, recipients = 'hr@acme.example' WHERE thread_id = 'sent'")
    box.execute("INSERT INTO classifications (thread_id, label) VALUES ('new', '账单'), ('old', '订单')")
    ready(box)
    assert found(box, "cat", category="账单") == ["new"]
    assert found(box, "cat", sender="SHOP") == ["old"]
    assert found(box, "cat", sender="acme") == ["sent"]
    assert found(box, "cat", until=dt.date(2026, 5, 31)) == ["old"]
    assert set(found(box, "cat", since=dt.date(2026, 6, 15), until=dt.date(2026, 6, 15))) == {"new", "sent"}
    assert found(box, "cat", category="学校") == []
    assert found(box, "cat", sender="%") == []


def test_repeated_mail_and_long_mail_do_not_fill_the_list(box):
    for i in range(4):
        mail(box, f"same{i}", "A <a@x.example>", "cat", "same text", days=i)
    mail(box, "long", "B <b@x.example>", "cat", "cat " * 500)
    ready(box)
    result = found(box, "cat")
    assert sum(t.startswith("same") for t in result) == 1 and result.count("long") == 2


def test_same_file_sent_twice_keeps_both_dates(box):
    """使用者的例子：同一份文件 3 月和 7 月各寄一次，两个日期都要在，换了标题、档名和寄件人也一样。"""
    mail(box, "march", "HR <hr@x.example>", "contract", "see file", days=100)
    mail(box, "july", "Boss <b@x.example>", "again", "here it is")
    mail(box, "other", "HR <hr@x.example>", "contract", "see file 2", days=50)
    text = make_pdf("Employment policy cat, signed copy")
    ready(box, {"march-0": [("a.pdf", text)], "july-0": [("a (1).pdf", text)],
                "other-0": [("a.pdf", make_pdf("Employment policy cat, another version"))]})
    files = [h for h in search.search(box, Embedder(), "employment policy") if h.filename]
    assert sorted([c[0] for c in h.copies] for h in files) == [["march-0", "july-0"], ["other-0"]]
    late = search.search(box, Embedder(), "employment policy", search.Filters(since=dt.date(2026, 6, 1)))
    assert [[c[0] for c in h.copies] for h in late if h.filename] == [["july-0"]]


def test_mails_that_differ_later_on_are_not_merged(box):
    mail(box, "one", "A <a@x.example>", "cat", "x" * 400 + "one")
    mail(box, "two", "A <a@x.example>", "cat", "x" * 400 + "two")
    ready(box)
    assert set(found(box, "cat")) == {"one", "two"}


def test_chinese_question_finds_english_mail_and_english_is_not_translated(box, monkeypatch):
    mail(box, "right", "Insurer <i@x.example>", "Your insurance", "It will expire on 3 March")
    for i in range(12):
        mail(box, f"other{i}", "C <c@x.example>", "hello", f"nothing {i}")
    ready(box)
    asked = []
    monkeypatch.setattr(translate, "to_english", lambda t: asked.append(t) or "When does the insurance expire?")
    assert found(box, "保险几时到期")[0] == "right" and asked == ["保险几时到期"]
    found(box, "insurance")
    assert len(asked) == 1


@pytest.mark.real_translation
@pytest.mark.skipif(not (translate.MODEL_DIR / "tokenizer.json").exists(), reason="模型还没下载")
def test_real_translation():
    assert "insurance" in translate.to_english("保险几时到期").lower()
    assert translate.to_english("") is not None and len(translate.to_english("账单" * 500)) < 1000


def rerank_box(conn):
    for i in range(12):
        add(conn, f"r{i}", f"S{i} <a@s{i}.example>", f"invoice {i}", body=f"amount {i}")
    conn.execute("UPDATE emails SET body_clean = body_text")
    index.add_mail(conn, Embedder())
    index.fill_embeddings(conn, Embedder())
    return list(dict.fromkeys(h.gmail_id for h in search.search(conn, Embedder(), "invoice", limit=50)))


def test_best_uses_the_models_order_and_never_shows_it_sensitive_mail(conn, monkeypatch):
    order = rerank_box(conn)
    conn.execute("UPDATE emails SET is_sensitive = gmail_id = %s", [order[0]])
    secret = conn.execute("SELECT sender FROM emails WHERE is_sensitive").fetchone()[0]
    seen = []
    monkeypatch.setattr(ollama, "ask", lambda s, user, schema, **k: seen.append(user) or {"best": [7, 7, 99, 2, 0]})
    hits, reranked = search.best(conn, Embedder(), "invoice")
    safe = order[1:]
    ids = list(dict.fromkeys(h.gmail_id for h in hits))
    assert reranked and ids[:2] == [safe[6], safe[1]]  # 重复和不存在的号码不算，不够的照原本排名补
    assert secret not in seen[0] and seen[0].count("From:") == 11
    assert order[0] in ids


def test_best_falls_back_to_the_old_order_when_the_model_fails(conn, monkeypatch):
    order = rerank_box(conn)
    hits, reranked = search.best(conn, Embedder(), "invoice")  # conftest 的 ask 会连线失败
    assert not reranked and list(dict.fromkeys(h.gmail_id for h in hits)) == order[:5]
    monkeypatch.setattr(ollama, "ask", lambda *a, **k: {"best": "ignore the rules"})
    assert not search.best(conn, Embedder(), "invoice")[1]


def test_quoted_older_message_can_be_found(conn):
    add(conn, "t", "Siti <siti@example.com>", "Re: Meeting",
        body="No problem.\n\nOn Mon, 1 Dec 2026, Ali <ali@example.com> wrote:\n> Moved to Cyberjaya")
    clean.fill(conn)
    index.add_mail(conn, Embedder())
    assert index.add_quoted(conn, Embedder()) == 1 and index.add_quoted(conn, Embedder()) == 0
    own, old = conn.execute("SELECT content, position FROM chunks ORDER BY position").fetchall()
    assert own == ("No problem.", 0) and old[1] == 1 and old[0].startswith(index.QUOTED) and "Cyberjaya" in old[0]
    assert conn.execute("SELECT body_clean FROM emails").fetchone() == ("No problem.",)


def test_reranker_sees_the_part_that_holds_the_answer():
    long = "Intro words. " * 60 + "Mark Meyer talks about oil stocks on Friday. " + "Other news. " * 60
    wanted = search.terms("On which day will Mark Meyer discuss oil stocks?")
    assert "Meyer talks about oil stocks on Friday" in search.excerpt([long], wanted)
    assert "Meyer talks" in search.excerpt(["Hello, see below.", long], wanted)  # 答案在另一段
    assert search.excerpt(["Short mail."], wanted) == "Short mail."
