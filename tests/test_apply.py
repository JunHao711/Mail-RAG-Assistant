"""v2：加 label、看出使用者的更正、学习、复原。假 Gmail + 测试数据库。"""
import numpy as np
import pytest

from mailpilot import apply, classify, labeling, ollama, sync
from mailpilot.gmail import GmailError, NotFound
from test_labeling import add, folders  # noqa: F401（备份写到暂存资料夹）

ORDER = ["求职", "账单", "学校", "推广", "其他"]
NAMES = {f"L{i}": name for i, name in enumerate(ORDER)}
ID = {name: i for i, name in NAMES.items()}


class Embedder:
    def query(self, text):
        v = np.zeros(384, dtype=np.float32)
        v["applied" in text] = 1
        return v


class FakeGmail:
    """模拟 Gmail 上的 label；conn 让测试可以「同步」。"""

    def __init__(self, conn):
        self.conn, self.labels, self.errors, self.calls = conn, {}, {}, []

    def change_our_labels(self, gmail_id, add=(), remove=()):
        self.calls.append(gmail_id)
        if gmail_id in self.errors:
            raise self.errors[gmail_id]
        self.labels[gmail_id] = (self.labels.get(gmail_id, {"INBOX", "Mine"}) | set(add)) - set(remove)
        return sorted(self.labels[gmail_id])

    def user_sets(self, gmail_id, *categories):
        self.labels[gmail_id] = {"INBOX", "Mine"} | {ID[c] for c in categories}
        self.sync(gmail_id)

    def sync(self, gmail_id):
        self.conn.execute("UPDATE emails SET labels = %s WHERE gmail_id = %s",
                          [sorted(self.labels[gmail_id]), gmail_id])

    def mp(self, gmail_id):
        return {NAMES[i] for i in self.labels.get(gmail_id, ()) if i in NAMES}


@pytest.fixture
def box(conn):
    conn.execute("INSERT INTO sync_state (sync_start_date, last_history_id) VALUES (now(), '1')")
    conn.execute("""INSERT INTO sender_labels VALUES ('list@x.example', 0, '学校', now()),
                                                     ('mix@x.example', 1, '混合', now())""")
    for i in range(8):  # 训练资料
        add(conn, f"train{i}", "S <train@x.example>", "applied" if i % 2 else "sale")
        conn.execute("INSERT INTO labeled_threads VALUES (%s, %s, 'train', %s, %s, now())",
                     [f"train{i}", f"train{i}-0", i, "求职" if i % 2 else "推广"])
    conn.execute("UPDATE emails SET date = now() - interval '1 year'")
    return conn


def run(conn, gmail, limit=None):
    """和真的 run 一样的顺序。"""
    conn.execute("UPDATE emails SET body_clean = body_text")
    apply.check_labels_exist(conn, NAMES)
    changes = apply.read_changes(conn, NAMES, ORDER)
    apply.classify_new(conn, Embedder())
    todo = apply.waiting(conn, NAMES, apply.start_time(conn, save=True), limit)
    return changes, apply.add_labels(conn, gmail, todo, NAMES)


def start(conn):
    conn.execute("UPDATE sync_state SET labeling_since = now() - interval '1 day'")


def test_every_new_mail_gets_one_label_and_second_run_does_nothing(box):
    start(box)
    add(box, "a", "S <list@x.example>")
    add(box, "b", "S <new@y.example>", "You applied")
    add(box, "c", "me@x.example", sent=True)
    g = FakeGmail(box)
    changes, result = run(box, g)
    assert not changes and result["done"] == 2
    assert g.mp("a-0") == {"学校"} and g.mp("b-0") in ({"求职"}, {"推广"})
    assert g.labels["a-0"] >= {"INBOX", "Mine"}  # 使用者自己的 label 不动
    assert not any(i.startswith(("train", "c")) for i in g.calls)  # 旧信和寄出的不加
    assert box.execute("SELECT count(*) FROM classifications").fetchone()[0] == 10  # 旧信也分类，只存数据库
    changes, result = run(box, g)
    assert not changes and not result


def test_new_reply_in_thread_keeps_category_and_only_reply_is_labeled(box):
    start(box)
    add(box, "a", "S <list@x.example>")
    g = FakeGmail(box)
    run(box, g)
    add(box, "a", "S <mix@x.example>", "applied", n=1)
    run(box, g)
    assert g.calls == ["a-0", "a-1"] and g.mp("a-1") == {"学校"}


def test_user_change_is_never_overwritten_and_unknown_sender_is_learned(box):
    start(box)
    add(box, "a", "S <New@y.example>", "sale")
    g = FakeGmail(box)
    run(box, g)
    g.user_sets("a-0", "账单")
    changes, result = run(box, g)
    assert changes["corrected"] == changes["learned"] == 1 and not result
    assert g.mp("a-0") == {"账单"}
    add(box, "a", "S <new@y.example>", n=1)
    add(box, "b", "S <new@y.example>", "sale")
    changes, _ = run(box, g)
    assert not changes and g.mp("a-1") == g.mp("b-0") == {"账单"} and g.mp("a-0") == {"账单"}
    g.user_sets("b-0", "求职")  # 学错了可以再改
    run(box, g)
    add(box, "c", "S <new@y.example>")
    run(box, g)
    assert g.mp("c-0") == {"求职"}


def test_added_second_label_counts_as_the_new_one_and_change_back_works(box):
    start(box)
    add(box, "a", "S <list@x.example>")
    g = FakeGmail(box)
    run(box, g)
    label = lambda: box.execute("SELECT label FROM classifications WHERE thread_id = 'a'").fetchone()[0]
    g.user_sets("a-0", "学校", "推广")  # 没拿掉原本的
    run(box, g)
    assert label() == "推广" and g.mp("a-0") == {"学校", "推广"}
    g.user_sets("a-0", "学校")
    run(box, g)
    assert label() == "学校"


def test_listed_sender_is_not_changed_by_one_correction(box):
    start(box)
    add(box, "a", "S <list@x.example>")
    g = FakeGmail(box)
    run(box, g)
    g.user_sets("a-0", "账单")
    changes, _ = run(box, g)
    assert changes["corrected"] == 1 and changes["learned"] == 0
    add(box, "b", "S <list@x.example>")
    run(box, g)
    assert g.mp("b-0") == {"学校"}


def test_mixed_sender_correction_becomes_training_example(box):
    start(box)
    add(box, "a", "S <mix@x.example>")
    g = FakeGmail(box)
    run(box, g)
    g.user_sets("a-0", "账单")
    run(box, g)
    assert box.execute("SELECT split, label FROM labeled_threads WHERE thread_id = 'a'").fetchone() == ("train", "账单")
    assert classify.sender_list(box)["mix@x.example"] == "混合"
    assert "账单" in classify.train(box, classify.vectors(box)).classes_


def test_removed_label_is_respected_for_the_whole_thread(box):
    start(box)
    add(box, "a", "S <new@y.example>")
    g = FakeGmail(box)
    run(box, g)
    g.user_sets("a-0")
    changes, result = run(box, g)
    assert changes["removed"] == 1 and not result
    add(box, "a", "S <new@y.example>", n=1)
    run(box, g)
    assert g.mp("a-0") == g.mp("a-1") == set()
    assert "new@y.example" not in classify.sender_list(box)
    assert box.execute("SELECT label FROM classifications WHERE thread_id = 'a'").fetchone()[0] == "其他"


def test_label_set_by_user_before_us_is_kept(box):
    start(box)
    add(box, "a", "S <new@y.example>")
    g = FakeGmail(box)
    g.user_sets("a-0", "账单")
    changes, result = run(box, g)
    assert changes["learned"] == 1 and not result and g.mp("a-0") == {"账单"}


def test_crash_after_gmail_change_is_not_a_correction(box):
    start(box)
    add(box, "a", "S <new@y.example>")
    g = FakeGmail(box)
    run(box, g, limit=0)
    category = box.execute("SELECT label FROM classifications WHERE thread_id = 'a'").fetchone()[0]
    g.user_sets("a-0", category)  # Gmail 已改，但没来得及记录
    changes, result = run(box, g)
    assert not changes and not result
    assert box.execute("SELECT action, labels FROM action_log").fetchall() == [("label", [category])]


def test_one_bad_mail_is_skipped_but_three_failures_in_a_row_stop(box):
    start(box)
    for i in range(5):
        add(box, f"m{i}", "S <list@x.example>", n=i)
    g = FakeGmail(box)
    g.errors = {"m4-4": GmailError(400, "x"), "m3-3": NotFound(404, "notFound")}
    _, result = run(box, g)
    assert (result["done"], result["failed"], result["gone"]) == (3, 1, 1)
    for i in range(5, 9):
        add(box, f"m{i}", "S <list@x.example>", n=i)
        g.errors[f"m{i}-{i}"] = GmailError(500, "x")
    with pytest.raises(sync.SyncError, match="连续 3 次"):
        run(box, g)
    g.errors = {}
    run(box, g)
    assert all(g.mp(f"m{i}-{i}") == {"学校"} for i in range(9))


def test_first_start_takes_the_latest_ten_and_dry_run_saves_nothing(box):
    for i in range(15):
        add(box, f"m{i}", "S <list@x.example>", n=i)
    assert apply.start_time(box, save=False)
    assert box.execute("SELECT labeling_since FROM sync_state").fetchone()[0] is None
    g = FakeGmail(box)
    run(box, g)
    assert sorted(g.calls) == sorted(f"m{i}-{i}" for i in range(5, 15))


def test_old_mail_labels_latest_received_of_each_thread(box):
    add(box, "a", "S <list@x.example>")
    add(box, "a", "S <list@x.example>", n=1)
    add(box, "a", "me@x.example", n=2, sent=True)
    box.execute("UPDATE emails SET body_clean = body_text")
    apply.classify_new(box, Embedder())
    todo = [t[0] for t in apply.waiting(box, NAMES)]
    assert len(todo) == 9 and "a-1" in todo and "a-0" not in todo


def test_deleted_gmail_label_stops_instead_of_looking_like_removals(box):
    start(box)
    add(box, "a", "S <list@x.example>")
    run(box, FakeGmail(box))
    with pytest.raises(sync.SyncError, match="AI/学校"):
        apply.check_labels_exist(box, {i: n for i, n in NAMES.items() if n != "学校"})


def test_undo_removes_only_system_labels_and_is_not_a_correction(box):
    start(box)
    add(box, "a", "S <list@x.example>")
    add(box, "b", "S <new@y.example>")
    g = FakeGmail(box)
    run(box, g)
    g.user_sets("b-0", "账单")
    apply.read_changes(box, NAMES, ORDER)
    assert apply.undo(box, g, NAMES)["done"] == 1
    assert g.mp("a-0") == set() and g.mp("b-0") == {"账单"} and g.labels["a-0"] == {"INBOX", "Mine"}
    assert not apply.read_changes(box, NAMES, ORDER)
    run(box, g)  # 重新启用后可以再加
    assert g.mp("a-0") == {"学校"}


def test_learned_flag_survives_backup_and_old_backups_still_load(box):
    box.execute("INSERT INTO sender_labels VALUES ('l@y.example', 9, '账单', now(), true)")
    labeling.backup(box)
    labeling.backup_senders(box)
    labeling.restore(box)
    learned = "SELECT address FROM sender_labels WHERE learned"
    assert box.execute(learned).fetchall() == [("l@y.example",)]
    labeling.save("senders", [("old@x.example", 0, "账单", None)])
    labeling.restore(box)
    assert box.execute("SELECT address, learned FROM sender_labels").fetchall() == [("old@x.example", False)]


CATEGORIES = {name: "说明" for name in ORDER}


def llm_box(conn, monkeypatch, answer="账单"):
    """新用户：一封都没标过。回传模型看过的文字。"""
    conn.execute("INSERT INTO sync_state (sync_start_date, last_history_id) VALUES (now(), '1')")
    for i in range(12):
        add(conn, f"m{i}", f"S <s{i}@x.example>", f"mail {i}", n=i)
    conn.execute("UPDATE emails SET body_clean = body_text, is_sensitive = (gmail_id = 'm11-11')")
    seen = []

    def ask(system, user, schema, **_):
        seen.append(user)
        if isinstance(answer, Exception):
            raise answer
        return {"label": answer}
    monkeypatch.setattr(ollama, "ask", ask)
    return seen


def test_new_user_without_labels_gets_labels_from_the_llm(conn, monkeypatch):
    seen = llm_box(conn, monkeypatch)
    assert not classify.enough(conn)
    since = apply.start_time(conn, save=True)
    r = apply.classify_with_llm(conn, CATEGORIES, {"账单": ["A | b"], "没有的类别": ["x"]}, since)
    assert r["done"] == 9 and r["sensitive"] == 1  # 最近 10 封，敏感信不给模型看
    assert len(seen) == 9 and not any("mail 11" in s for s in seen)
    g = FakeGmail(conn)
    assert apply.add_labels(conn, g, apply.waiting(conn, NAMES, since), NAMES)["done"] == 9 and g.mp("m10-10") == {"账单"}
    assert apply.classify_with_llm(conn, CATEGORIES, {}, since)["done"] == 0  # 第二次不会重做
    g.user_sets("m10-10", "求职")  # 更正后，同一个寄件人不用再问模型
    apply.read_changes(conn, NAMES, ORDER)
    add(conn, "new", "S <s10@x.example>", n=20)
    apply.classify_with_llm(conn, CATEGORIES, {}, since)
    assert len(seen) == 9 and conn.execute("SELECT label FROM classifications WHERE thread_id = 'new'").fetchone()[0] == "求职"


def test_llm_errors_are_explained_and_never_saved(conn, monkeypatch):
    llm_box(conn, monkeypatch, "没有这个类别")
    with pytest.raises(sync.SyncError, match="连续 3 次"):
        apply.classify_with_llm(conn, CATEGORIES, {})
    import requests
    monkeypatch.setattr(ollama, "ask", lambda *a, **k: (_ for _ in ()).throw(requests.ConnectionError()))
    with pytest.raises(sync.SyncError, match="请打开 Ollama"):
        apply.classify_with_llm(conn, CATEGORIES, {})
    assert conn.execute("SELECT count(*) FROM classifications").fetchone()[0] == 0


def test_classifier_takes_over_when_there_are_enough_labels(box, monkeypatch):
    assert not classify.enough(box)
    monkeypatch.setattr(classify, "ENOUGH", 8)
    assert classify.enough(box)
    box.execute("UPDATE labeled_threads SET label = '求职'")
    assert not classify.enough(box)  # 只有一种类别，训练不了
