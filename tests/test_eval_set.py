"""v3 题库：假邮件、假 LLM。"""
from mailpilot import eval_set, index
from test_labeling import add, folders  # noqa: F401（备份写到暂存资料夹）
from test_search import Embedder

import pytest


@pytest.fixture
def box(conn, folders):  # noqa: F811
    for i in range(120):
        add(conn, f"t{i}", f"C{i} <a@c{i}.example>", f"subject {i}", body=f"fact {i} " * 30)
        conn.execute("INSERT INTO classifications (thread_id, label) VALUES (%s, %s)",
                     [f"t{i}", ["求职", "账单", "学校"][i % 3]])
    add(conn, "secret", "S <s@s.example>", "code", body="secret " * 50)
    conn.execute("INSERT INTO classifications (thread_id, label) VALUES ('secret', '通知')")
    conn.execute("UPDATE emails SET body_clean = body_text, is_sensitive = thread_id = 'secret'")
    index.add_mail(conn, Embedder())
    index.fill_embeddings(conn, Embedder())
    return conn


def ask(row, absent, language):
    assert "secret" not in row[-1]
    return {"question": f"about {row[2]}?", "answer": "yes"}


def counts(conn, where="true"):
    return dict(conn.execute(f"SELECT split, count(*) FROM eval_questions WHERE {where} GROUP BY 1").fetchall())


def test_generate_fills_every_part_once(box):
    assert eval_set.generate(box, ask) == 112
    assert counts(box) == {"accept": 42, "tune": 14, "absent": 14, "exam": 42}
    assert box.execute("SELECT count(DISTINCT gmail_id) FROM eval_questions").fetchone()[0] == 112
    assert eval_set.generate(box, ask) == 0


def test_unusable_mail_is_skipped(box):
    answers = iter([None, None])
    assert eval_set.generate(box, lambda *a: next(answers, ask(*a))) == 112


def test_review_confirm_edit_reject_back_and_refill(box):
    eval_set.generate(box, ask)
    keys = iter(["", "e", "new question", "x", "?", "b", "x", "q"])
    eval_set.review(box, Embedder(), lambda p: "" if "新答案" in p else next(keys), lambda *_: None)
    assert sum(counts(box, "confirmed").values()) == 2 and sum(counts(box, "NOT confirmed").values()) == 1
    assert box.execute("SELECT count(*) FROM eval_questions WHERE question = 'new question' AND confirmed").fetchone()[0] == 1
    shown = []
    eval_set.review(box, Embedder(), lambda _: "", shown.append)
    assert counts(box, "confirmed") == eval_set.TARGET and "题库完成：80 题" in shown[-2]
    assert eval_set.generate(box, ask) == 0


def test_backup_and_restore(box):
    eval_set.generate(box, ask)
    eval_set.review(box, Embedder(), lambda _: "", lambda *_: None)
    box.execute("DELETE FROM eval_questions")
    assert eval_set.restore(box) == 112 and counts(box, "confirmed") == eval_set.TARGET


def test_rank_accepts_same_thread_and_identical_copy_only(box):
    assert eval_set.rank(box, Embedder(), "fact 7 subject 7", "t7-0") == 1
    assert eval_set.rank(box, Embedder(), "subject 7", "gone") is None


def test_recheck_shows_every_date_and_changes_only_repeated_ones(box):
    box.execute("""UPDATE emails SET (sender, subject, body_clean) =
                   (SELECT sender, subject, body_clean FROM emails WHERE gmail_id = 't1-0') WHERE gmail_id = 't2-0'""")
    for g in ("t1-0", "t5-0"):
        box.execute("""INSERT INTO eval_questions (split, gmail_id, is_pdf, question, answer, confirmed)
                       VALUES ('tune', %s, false, 'when?', 'March', true)""", [g])
    keys, shown = iter(["?", "e", "March and July"]), []
    eval_set.recheck(box, lambda _: next(keys), shown.append)
    assert box.execute("SELECT answer FROM eval_questions ORDER BY id").fetchall() == [("March and July",), ("March",)]
    assert any("一共出现 2 次" in s for s in shown)
    assert eval_set.rank(box, Embedder(), "fact 1 subject 1", "t2-0") == 1


def test_exam_is_blind_and_scores_both_ways(box, monkeypatch):
    for question, source in (("fact 7 subject 7", "t7-0"), ("fact 8 subject 8", "t50-0")):
        box.execute("""INSERT INTO eval_questions (split, gmail_id, is_pdf, question, answer, confirmed)
                       VALUES ('exam', %s, false, %s, 'x', true)""", [source, question])
    assert eval_set.exam(box, Embedder()) == 2  # 模型不能用：不存，也不算考过
    assert box.execute("SELECT count(runs) FROM eval_questions").fetchone()[0] == 0

    asked = []
    monkeypatch.setattr(eval_set.ollama, "ask", lambda s, user, schema, **k: asked.append(user) or {"best": [9, 8, 7, 6, 5]})
    assert eval_set.exam(box, Embedder()) == 0 and len(asked) == 2
    assert eval_set.exam(box, Embedder()) == 0 and len(asked) == 2  # 考过的不重跑
    plain, rerank = box.execute("SELECT runs->'plain', runs->'rerank' FROM eval_questions ORDER BY id").fetchall()[1]
    assert len(plain) == len(rerank) == 5 and plain != rerank and "t8-0" in plain
    assert eval_set.results(box)[1]["plain"] == (1, 1)

    shown, mails = [], []

    def read(_):
        mails[:] = eval_set.results(box)[0][0][3]
        return keys.pop(0) if keys else "q"
    keys = ["99", "v1", "0", "b"]
    eval_set.judge(box, Embedder(), read, shown.append)
    assert sum("请输入信的号码" in x for x in shown) == 1
    assert not any("plain" in x or "rerank" in x.lower() for x in shown)
    box.execute("UPDATE eval_questions SET judged = '{}'")
    while todo := eval_set.results(box)[0]:
        ids = todo[0][3]
        key = str(ids.index("t8-0") + 1) if "t8-0" in ids else "0"
        answers = iter([key, "q"])
        eval_set.judge(box, Embedder(), lambda _: next(answers), lambda *_: None)
    assert eval_set.results(box)[1]["plain"] == (1, 2)
    before = box.execute("SELECT judged, runs FROM eval_questions ORDER BY id").fetchall()
    eval_set.restore(box)
    assert box.execute("SELECT judged, runs FROM eval_questions ORDER BY id").fetchall() == before


def test_restore_reads_backup_without_judged(box):
    eval_set.labeling.save("eval", [["accept", "t1-0", False, "q", "a", True]])
    assert eval_set.restore(box) == 1
    assert box.execute("SELECT judged FROM eval_questions").fetchone() == ({},)
