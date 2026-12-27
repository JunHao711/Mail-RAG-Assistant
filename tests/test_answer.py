"""回答、模型的切换（R9）和假邮件。假模型，不连网。"""
import datetime as dt
import tomllib

import pytest
import requests

from mailpilot import answer, demo, demo_eval, index, llm, ollama, pdf, sync
from test_labeling import add
from test_search import Embedder


class NoNetwork:
    @staticmethod
    def post(*args, **kwargs):
        raise AssertionError("不应该连网")


def fill(conn, prefix):
    for i, secret in enumerate((False, False, True)):
        add(conn, f"{prefix}{i}", f"Shop{i} <a@s{i}.example>", f"invoice {i}", body=f"total RM {i}0")
        conn.execute("UPDATE emails SET is_sensitive = %s WHERE thread_id = %s", [secret, f"{prefix}{i}"])
    conn.execute("UPDATE emails SET body_clean = body_text")
    index.add_mail(conn, Embedder())
    index.fill_embeddings(conn, Embedder())


def reply(monkeypatch, **kwargs):
    """假模型：挑信时照原本的顺序，回答时回传指定的内容。回传它看过的文字。"""
    seen = []

    def ask(system, user, schema, **_):
        seen.append(user)
        return {"best": [1, 2]} if "best" in schema["properties"] else kwargs
    monkeypatch.setattr(ollama, "ask", ask)
    return seen


def test_real_mail_never_goes_to_the_api(conn, monkeypatch):
    monkeypatch.setattr(llm, "requests", NoNetwork)
    schema = {"type": "object", "properties": {}}

    def blocked():
        with pytest.raises(llm.RealMailError):
            llm.ask(conn, "s", "u", schema, 100, provider="api")
        with pytest.raises(llm.RealMailError):
            answer.ask(conn, Embedder(), "invoice", provider="api")
    fill(conn, "demo-")
    blocked()  # 都是假邮件，但不是假邮件专用的数据库
    monkeypatch.setattr(llm, "DEMO_DB", conn.info.dbname)
    assert llm.only_fake_mail(conn)
    add(conn, "18c2f0a1b2c3d4e5", "Real <a@real.example>", "real", body="real")
    assert not llm.only_fake_mail(conn)
    blocked()  # 混进一封不是假的就挡
    conn.execute("DELETE FROM emails")
    assert not llm.only_fake_mail(conn)


def test_fake_mail_uses_the_api(conn, monkeypatch):
    fill(conn, "demo-")
    monkeypatch.setattr(llm, "DEMO_DB", conn.info.dbname)
    monkeypatch.setattr(llm.config, "secret", lambda name: "key")
    sent = []

    class Response:
        raise_for_status = staticmethod(lambda: None)
        json = staticmethod(lambda: {"choices": [{"message": {"content": '{"ok": true}'}}]})
    monkeypatch.setattr(llm.requests, "post", lambda url, **k: sent.append((url, k["json"]["model"])) or Response)
    assert llm.ask(conn, "s", "u", {"type": "object", "properties": {}}, 100, provider="api") == {"ok": True}
    assert sent == [(llm.URL, llm.config.load()["llm"]["api_model"])]


def test_sources_come_from_the_database(conn, monkeypatch):
    fill(conn, "t")
    seen = reply(monkeypatch, found=True, answer="RM 10, see http://bad.example/x or bad.example", sources=[2, 2, 9])
    a = answer.ask(conn, Embedder(), "invoice")
    assert a.found and len(a.sources) == 1 and a.sources[0].sender.startswith("Shop")
    assert "bad.example" not in a.text and "RM 10" in a.text
    assert all("Shop2" not in text for text in seen)  # 敏感信没给模型看


@pytest.mark.parametrize("bad", [dict(found=False, answer="", sources=[]), dict(found=True, answer="RM 5", sources=[]),
                                 dict(found=True, answer="RM 5", sources=[7]), dict(found=True, answer=" ", sources=[1])])
def test_says_not_found_without_a_real_source(conn, monkeypatch, bad):
    fill(conn, "t")
    reply(monkeypatch, **bad)
    a = answer.ask(conn, Embedder(), "invoice")
    assert not a.found and a.text == answer.NOT_FOUND and not a.sources


def test_lists_mail_when_the_model_fails(conn):
    fill(conn, "t")
    a = answer.ask(conn, Embedder(), "invoice")  # conftest 的假模型会连线失败
    assert a.failed and not a.found and a.mails


def test_email_addresses_survive_link_removal():
    assert answer._LINK.sub("", "Write to hr@big.example, total RM 1,250.50 at 9:30 a.m.") == \
        "Write to hr@big.example, total RM 1,250.50 at 9:30 a.m."


def test_fake_mail_file_goes_through_the_real_pipeline(conn, monkeypatch):
    with pytest.raises(sync.SyncError):
        demo.load(conn, Embedder())  # 不是假邮件专用的数据库就不清空
    monkeypatch.setattr(llm, "DEMO_DB", conn.info.dbname)
    mails = tomllib.loads(demo.FILE.read_text(encoding="utf-8"))["mail"]
    for _ in range(2):  # 可以重复载入
        r = demo.load(conn, Embedder())
        assert r["saved"] == len(mails) >= 100 and r["failed"] == 0
        assert r["files"]["read"] == sum("pdf_text" in m for m in mails)
    assert llm.only_fake_mail(conn) and sum(m.get("attack", False) for m in mails) == 5
    assert all(m["from"].rstrip(">").endswith(".example") for m in mails)
    assert conn.execute("SELECT count(*) FROM emails WHERE is_sensitive").fetchone()[0] >= 3


def test_pdf_round_trip():
    assert pdf.extract(demo.make_pdf("First (one) line\nSecond line of text"))[0].split("\n") == [
        "First (one) line", "Second line of text"]


def test_exam_questions_match_the_fake_mail():
    mails = {m["id"]: m for m in tomllib.loads(demo.FILE.read_text(encoding="utf-8"))["mail"]}
    questions, many = demo_eval.load(), demo_eval.load(demo_eval.MANY)
    assert len(questions) == 30 and len(many) == 10
    for q in questions + many:
        assert ("must" in q) == ("mails" in q) and all(not mails[i].get("attack") for i in q.get("mails", []))
        if "must" in q:  # 标准答案自己要能通过比对
            assert demo_eval.grade(q, answer.Answer(q["answer"], True, "m", True)), q["question"]


def test_exam_grades_answer_and_retrieval_apart(conn):
    fill(conn, "t")
    mails = answer.ask(conn, Embedder(), "invoice").mails
    q = {"kind": "single", "question": "?", "answer": "RM 10", "must": [["RM 10"]], "mails": [mails[0].gmail_id]}
    right = answer.Answer("It is **RM  10**.", True, "m", True, mails=mails)
    wrong = answer.Answer("RM 20", True, "m", True, mails=mails[1:])
    lost = answer.Answer(answer.NOT_FOUND, False, "m", True)
    broken = answer.Answer("", False, "m", False, failed=True)
    assert [demo_eval.grade(q, a) for a in (right, wrong, lost, broken)] == [True, False, False, False]
    assert demo_eval.retrieved(q, right) and not demo_eval.retrieved(q, wrong)
    clock = q | {"must": [["12:35am"]]}
    assert demo_eval.grade(clock, answer.Answer("At 12:35 a.m. on 12 June", True, "m", True))
    absent = {"kind": "absent", "question": "?", "answer": "找不到"}
    assert [demo_eval.grade(absent, a) for a in (right, lost, broken)] == [False, True, False]
    assert "回答正确：1/2" in demo_eval.report([(q, right), (absent, right)])
