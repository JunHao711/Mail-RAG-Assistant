"""v2 阶段 4：向量和训练；用分类器挑最后一批。用假的 embedding。"""
import numpy as np

from mailpilot import classify, labeling
from test_labeling import add, rows


class Fake:
    calls = 0

    def query(self, text):
        self.calls += 1
        v = np.zeros(384, dtype=np.float32)
        v["applied" in text] = 1
        v[2] = len(text) % 7 / 10
        return v


def test_vectors_resume_and_are_deleted_with_the_mail(conn):
    for i in range(3):
        add(conn, f"t{i}")
    add(conn, "t0", n=1)
    add(conn, "sent", sent=True)
    conn.execute("UPDATE emails SET body_clean = body_text")
    fake = Fake()
    assert classify.fill_vectors(conn, fake) == 3 and fake.calls == 6
    assert set(classify.vectors(conn)) == {"t0-1", "t1-0", "t2-0"}
    assert classify.fill_vectors(conn, fake) == 0
    conn.execute("DELETE FROM emails WHERE gmail_id = 't1-0'")
    assert set(classify.vectors(conn)) == {"t0-1", "t2-0"}
    conn.execute("UPDATE mail_vectors SET model = 'old'")
    assert classify.vectors(conn) == {} and classify.fill_vectors(conn, fake) == 2


def test_last_batch_is_training_only_and_runs_once(conn):
    with conn.transaction():
        for i in range(400):
            add(conn, f"ad{i}", f"S <s{i}@x.example>")
        for i in range(60):
            add(conn, f"job{i}", f"HR <hr{i % 15}@y.example>", "You applied")
        conn.execute("UPDATE emails SET body_clean = body_text, subject = lower(subject)")
        labeled = ([(f"job{i}", "train", "求职") for i in range(20)]
                   + [(f"ad{i}", "train", ("个人", "账单", "推广")[i % 3]) for i in range(240)]
                   + [(f"ad{i}", "test", "测试专用") for i in range(240, 290)])
        for n, (thread, split, label) in enumerate(labeled):
            conn.execute("INSERT INTO labeled_threads VALUES (%s, %s, %s, %s, %s, now())",
                         [thread, f"{thread}-0", split, n, label])
    classify.fill_vectors(conn, Fake())
    before = {r[0] for r in rows(conn)}
    assert labeling.create_last(conn) == 60
    new = rows(conn, "position >= 310")
    assert len(new) == 60 and all(r[1] == "train" and r[2] is None and r[0] not in before for r in new)
    assert len([r for r in new if r[0].startswith('job')]) >= 20  # 最像求职的优先
    assert labeling.create_last(conn) == 0  # 还没标完
    conn.execute("UPDATE labeled_threads SET label = '其他' WHERE label IS NULL")
    assert labeling.create_last(conn) == 0  # 只抽一次
    top = conn.execute("""SELECT max(n) FROM (SELECT count(*) n FROM labeled_threads
        JOIN emails USING (gmail_id) WHERE position >= 310 GROUP BY sender) s""").fetchone()[0]
    assert top <= labeling.MAX_LAST_PER_SENDER


def test_every_mail_gets_a_category_list_first_then_ai():
    class Model:
        classes_ = np.array(["求职", "推广"])
        def predict_proba(self, x): return np.array([[x[0], 1 - x[0]]])
    senders = {"a@x.example": "账单", "m@x.example": classify.MIXED}
    def decide(sender, p): return classify.decide(senders, Model(), sender, p)
    assert decide("A <A@X.example>", .9) == ("账单", None)
    assert decide("m@x.example", .8) == ("求职", .8)
    assert decide("new@x.example", .49) == ("推广", .51)  # 没见过，信心低也要选
    assert decide("", .9) == ("求职", .9)


def test_training_uses_all_labels_including_spent_test_set(conn):
    for i in range(20):
        add(conn, f"t{i}", subject="applied" if i % 2 else "sale")
        conn.execute("INSERT INTO labeled_threads VALUES (%s, %s, %s, %s, %s, now())",
                     [f"t{i}", f"t{i}-0", "test" if i % 2 else "train", i, "求职" if i % 2 else "推广"])
    conn.execute("UPDATE emails SET body_clean = body_text")
    classify.fill_vectors(conn, Fake())
    known = classify.vectors(conn)
    model = classify.train(conn, known)
    assert [classify.decide({}, model, "x@y.example", known[f"t{i}-0"])[0] for i in (0, 1)] == ["推广", "求职"]
