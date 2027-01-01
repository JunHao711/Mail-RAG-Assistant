"""v2 阶段 2：抽样、标记、备份。"""
import random

import pytest

from mailpilot import auth, config, labeling

CATEGORIES = {"求职": "x", "账单": "y", "其他": "z"}


@pytest.fixture(autouse=True)
def folders(tmp_path, monkeypatch):
    monkeypatch.setattr(auth, "SECRET_DIR", tmp_path / "secret")
    monkeypatch.setattr(auth, "KEY_FILE", tmp_path / "secret" / "token.key")
    monkeypatch.setattr(labeling, "BACKUP_DIR", tmp_path / "backups")


def add(conn, thread, sender="Shop <news@shop.example>", subject="Big sale", sent=False, body="BODY", n=0):
    conn.execute(
        """INSERT INTO emails (gmail_id, thread_id, sender, recipients, subject, date, body_text,
           labels, is_read, is_sent, is_sensitive)
           VALUES (%s, %s, %s, '', %s, now() + %s * interval '1 minute', %s, '{}', true, %s, false)""",
        [f"{thread}-{n}", thread, sender, subject, n, body, sent])


@pytest.fixture
def mailbox(conn):
    with conn.transaction():
        for i in range(600):
            add(conn, f"ad{i}", f"Shop <news@shop{i % 150}.example>")
        for i in range(15):
            add(conn, f"job{i}", f"HR <noreply@company{i}.example>", "Your application was received")
        for i in range(30):
            add(conn, f"sent{i}", "me@example.com", "Hello", sent=True)
    return conn


def rows(conn, where="true"):
    return conn.execute(f"SELECT thread_id, split, label FROM labeled_threads WHERE {where} ORDER BY position").fetchall()


def test_sample_sizes_rare_boost_and_no_sent_only(mailbox):
    labeling.create_sample(mailbox, random.Random(1))
    sample = rows(mailbox)
    assert len([r for r in sample if r[1] == "test"]) == 50
    assert len([r for r in sample if r[1] == "train"]) == 200
    assert not [r for r in sample if r[0].startswith("sent")]
    test_jobs = len([r for r in sample if r[0].startswith("job") and r[1] == "test"])
    train_jobs = len([r for r in sample if r[0].startswith("job") and r[1] == "train"])
    assert train_jobs == 15 - test_jobs  # 少见的类别全部抽进训练
    labeling.create_sample(mailbox)
    assert rows(mailbox) == sample  # 不会重抽


def test_one_sender_cannot_dominate_training(conn):
    with conn.transaction():
        for i in range(400):
            add(conn, f"big{i}", "Big <news@big.example>")
        for i in range(300):
            add(conn, f"s{i}", f"S <news@s{i}.example>")
    labeling.create_sample(conn, random.Random(1))
    assert len(rows(conn, "split = 'train' AND thread_id LIKE 'big%'")) <= labeling.MAX_PER_SENDER


def test_latest_received_message_is_used(conn):
    with conn.transaction():
        for i in range(250):
            add(conn, f"t{i}")
    add(conn, "t0", n=1)
    add(conn, "t0", n=2, sent=True)
    labeling.create_sample(conn)
    assert conn.execute("SELECT gmail_id FROM labeled_threads WHERE thread_id='t0'").fetchone()[0] == "t0-1"


def test_too_few_threads(conn):
    with pytest.raises(labeling.LabelError, match="sync"):
        labeling.create_sample(conn)
    add(conn, "a")
    add(conn, "b")
    labeling.create_sample(conn)  # 小 inbox 也可以标
    assert sorted(r[:2] for r in rows(conn)) == [("a", "train"), ("b", "train")]


def answers(*values):
    it = iter(values)
    return lambda _: next(it)


def test_label_back_quit_and_resume(mailbox):
    out = []
    labeling.run(mailbox, CATEGORIES, answers("1", "99", "abc", "", "2", "b", "3", "q"), out.append)
    assert [r[2] for r in rows(mailbox)][:3] == ["求职", "其他", None]
    labeling.run(mailbox, CATEGORIES, answers("2", "q"), out.append)
    assert [r[2] for r in rows(mailbox)][:4] == ["求职", "其他", "账单", None]


def test_finishing_all(mailbox):
    out = []
    labeling.run(mailbox, CATEGORIES, lambda _: "3", out.append)
    assert len(rows(mailbox, "label = '其他'")) == 250
    assert any("250/250" in str(line) for line in out)


def test_mail_cannot_control_terminal(conn):
    with conn.transaction():
        for i in range(250):
            add(conn, f"t{i}", subject="x\x1b[2Jy\u202e", body="\x1b]0;evil\x07hi")
    out = []
    labeling.run(conn, CATEGORIES, answers("q"), out.append)
    assert not {"\x1b", "\x07", "\u202e"} & set("".join(out))


def test_backup_is_encrypted_and_restores(mailbox):
    labeling.run(mailbox, CATEGORIES, answers("1", "2", "q"), lambda _: None)
    before = rows(mailbox)
    blob = next(labeling.BACKUP_DIR.glob("*.enc")).read_bytes()
    assert before[0][0].encode() not in blob and "求职".encode() not in blob
    mailbox.execute("DELETE FROM labeled_threads")
    assert labeling.restore(mailbox) == 2
    assert rows(mailbox) == before


def test_bad_backup_does_not_touch_labels(mailbox):
    labeling.run(mailbox, CATEGORIES, answers("1", "q"), lambda _: None)
    before = rows(mailbox)
    next(labeling.BACKUP_DIR.glob("*.enc")).write_bytes(b"broken")
    with pytest.raises(labeling.LabelError, match="没有改动"):
        labeling.restore(mailbox)
    assert rows(mailbox) == before


def test_config_has_the_agreed_categories_in_order():
    assert list(config.load()["categories"]) == [
        "求职", "账单", "学校", "个人", "订单", "通知", "职位推荐", "推广", "其他"]


def test_old_labels_are_merged_and_original_backed_up(mailbox):
    labeling.create_sample(mailbox)
    mailbox.execute("UPDATE labeled_threads SET label = '社交' WHERE position < 5")
    mailbox.execute("UPDATE labeled_threads SET label = '求职' WHERE position = 5")
    labeling.run(mailbox, CATEGORIES, answers("q"), lambda _: None)
    assert [r[2] for r in rows(mailbox)][:7] == ["推广"] * 5 + ["求职", None]
    first = sorted(labeling.BACKUP_DIR.glob("*.enc"))[0]
    assert "社交" in [r[4] for r in labeling.json.loads(auth.cipher().decrypt(first.read_bytes()))]


def test_extra_batch_targets_rare_training_only_and_runs_once(mailbox):
    with mailbox.transaction():
        for i in range(40):
            add(mailbox, f"order{i}", f"Shop <noreply@store{i % 5}.example>", "Your order has shipped")
        for i in range(30):
            add(mailbox, f"friend{i}", f"Ali <ali{i}@example.com>", "Hi")
    labeling.create_sample(mailbox, random.Random(1))
    assert labeling.create_extra(mailbox) == 0  # 第一批还没标完
    mailbox.execute("UPDATE labeled_threads SET label = '其他'")
    before = {r[0] for r in rows(mailbox)}
    n = labeling.create_extra(mailbox, random.Random(1))
    extra = rows(mailbox, "position >= 250")
    assert 0 < n == len(extra) <= 60
    assert all(r[1] == "train" and r[0] not in before for r in extra)
    assert all(r[0].startswith(("order", "friend", "job")) for r in extra)
    assert len([r for r in extra if r[0].startswith("order")]) <= 15  # 5 个寄件人，各最多 3 个
    mailbox.execute("UPDATE labeled_threads SET label = '其他'")
    assert labeling.create_extra(mailbox) == 0  # 不会再抽一次


def test_review_clears_only_job_like_titles_and_keeps_a_backup(mailbox):
    labeling.create_sample(mailbox, random.Random(1))
    assert labeling.review_job_replies(mailbox) == 0  # 还没标完，不清
    mailbox.execute("UPDATE labeled_threads SET label = '其他'")
    jobs = [r[0] for r in rows(mailbox, "thread_id LIKE 'job%'")]
    mailbox.execute("UPDATE labeled_threads SET label = '求职' WHERE thread_id = %s", [jobs[0]])
    before = rows(mailbox)
    assert labeling.review_job_replies(mailbox) == len(jobs) - 1 > 0
    assert [r[0] for r in rows(mailbox, "label IS NULL")] == jobs[1:]
    assert labeling.review_job_replies(mailbox) == 0  # 中途停下再执行，不会清掉新答案
    labeling.restore(mailbox)
    assert rows(mailbox) == before


def test_senders_are_labeled_by_volume_resume_and_restore(mailbox):
    with mailbox.transaction():
        for i in range(9):
            add(mailbox, f"big{i}", "Big <News@Big.example>", f"x\x1b[2J{i}")
        add(mailbox, "mine", "me@big.example", sent=True)
    out = []
    labeling.label_senders(mailbox, CATEGORIES, answers("1", "9", "4", "b", "2", "q"), out.append)
    top = "SELECT address, label FROM sender_labels ORDER BY position"
    got = mailbox.execute(top).fetchall()
    assert len(got) == labeling.TOP_SENDERS
    assert got[0] == ("news@big.example", "求职") and got[1][1] == "账单" and got[2][1] is None
    assert "\x1b" not in "".join(out) and "共 9 个对话" in "".join(out)
    labeling.label_senders(mailbox, CATEGORIES, answers("4", "q"), out.append)
    before = mailbox.execute(top).fetchall()
    assert before[2][1] == labeling.MIXED and before[0][1] == "求职"
    labeling.run(mailbox, CATEGORIES, answers("1", "q"), out.append)
    mailbox.execute("UPDATE sender_labels SET label = '其他'")
    labeling.restore(mailbox)
    assert mailbox.execute(top).fetchall() == before


def test_review_senders_fixes_only_conflicts_and_resumes(conn):
    marks = {"a": ["求职", "账单"], "b": ["账单", "其他"], "c": ["其他"], "d": ["其他"]}
    for i, (name, labels) in enumerate(marks.items()):
        conn.execute("INSERT INTO sender_labels VALUES (%s, %s, %s, now())",
                     [f"{name}@x.example", i, "混合" if name == "d" else "其他"])
        for n, label in enumerate(labels):
            add(conn, f"{name}{n}", f"S <{name.upper()}@x.example>", "x\x1b[2J")
            conn.execute("INSERT INTO labeled_threads VALUES (%s, %s, 'train', %s, %s, now())",
                         [f"{name}{n}", f"{name}{n}-0", i * 10 + n, label])
    out = []
    # a：先选账单但反悔，再选求职；然后停
    labeling.review_senders(conn, CATEGORIES, answers("b", "2", "n", "1", "", "q"), out.append)
    assert [r[2] for r in rows(conn)] == ["求职", "求职", "账单", "其他", "其他", "其他"]
    labeling.review_senders(conn, CATEGORIES, answers("4"), out.append)  # 只剩 b，选混合
    assert [r[2] for r in rows(conn)] == ["求职", "求职", "账单", "其他", "其他", "其他"]
    assert [r[0] for r in conn.execute("SELECT label FROM sender_labels ORDER BY position")] == [
        "求职", "混合", "其他", "混合"]
    labeling.review_senders(conn, CATEGORIES, answers(), out.append)
    assert "没有冲突" in out[-1] and "\x1b" not in "".join(out)
    first = sorted(labeling.BACKUP_DIR.glob("labels-*.enc"))[0]
    assert [r[4] for r in labeling.json.loads(auth.cipher().decrypt(first.read_bytes()))].count("账单") == 2


def test_new_test_set_replaces_the_old_one_once_and_is_never_reviewed(mailbox):
    mailbox.execute("""INSERT INTO labeled_threads SELECT DISTINCT ON (thread_id) thread_id, gmail_id,
        CASE WHEN n <= 50 THEN 'test' ELSE 'train' END, n, '其他', now()
        FROM (SELECT *, row_number() OVER (ORDER BY gmail_id) n FROM emails WHERE NOT is_sent) e WHERE n <= 370""")
    old = {r[0] for r in rows(mailbox)}
    with pytest.raises(labeling.LabelError, match="还没标完"):
        labeling.create_test(mailbox)  # 寄件人还没选
    assert len(rows(mailbox, "split = 'test'")) == 50
    mailbox.execute("""INSERT INTO sender_labels SELECT DISTINCT split_part(split_part(sender, '<', 2), '>', 1),
        0, '其他', now() FROM emails WHERE NOT is_sent""")
    assert labeling.create_test(mailbox) == 100
    new = rows(mailbox, "split = 'test'")
    assert len(new) == 100 and not old & {r[0] for r in new} and all(r[2] is None for r in new)
    assert not [r for r in new if r[0].startswith("sent")]
    assert len(rows(mailbox, "split = 'train' AND label = '其他'")) == 370
    assert labeling.create_test(mailbox) == 0
    mailbox.execute("UPDATE labeled_threads SET label = '求职' WHERE split = 'test'")
    out = []
    labeling.review_senders(mailbox, CATEGORIES, answers(), out.append)
    assert "没有冲突" in out[0]
