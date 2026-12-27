"""阶段 6：统计报告。假邮件 + 测试数据库。"""
import datetime as dt

from mailpilot import report


def add(conn, n, sender, labels=("INBOX",), day=1):
    for _ in range(n):
        i = conn.execute("SELECT count(*) FROM emails").fetchone()[0]
        conn.execute(
            """INSERT INTO emails VALUES (%s, 't', %s, '', 'SUBJECT-TEXT', %s, 'BODY-TEXT', %s,
               %s, %s, false)""",
            [str(i), sender, dt.datetime(2026, 1, day, 12, tzinfo=dt.timezone.utc), list(labels),
             "UNREAD" not in labels, "SENT" in labels])


def section(text, title):
    return text.split(f"## {title}")[1].split("\n## ")[0]


def test_counts_merge_by_address_and_exclude_sent(conn):
    add(conn, 2, "Old Name <Shop@Example.com>", ["UNREAD", "CATEGORY_PROMOTIONS"], day=1)
    add(conn, 2, "New Name <shop@example.com>", ["CATEGORY_PROMOTIONS"], day=2)
    add(conn, 1, "friend@example.com", day=3)
    add(conn, 9, "me@example.com", ["SENT"])
    text = report.build(conn)
    assert "收到 5 封（未读 2 封，来自 2 个寄件人），寄出 9 封" in text
    top = section(text, "寄最多的前 20 名")
    assert "| 1 | New Name | shop@example.com | 4 | 2 | 50% |" in top
    assert "| 2 |  | friend@example.com | 1 | 0 | 0% |" in top
    assert "me@example.com" not in text
    category = section(text, "Gmail 内建类别")
    assert "| Promotions（促销） | 4 | 80% |" in category and "| 没有类别 | 1 | 20% |" in category
    assert "friend" not in section(text, "未读最多的前 20 名")


def test_only_top_20(conn):
    for i in range(25):
        add(conn, 1, f"s{i:02}@example.com", ["UNREAD"])
    text = report.build(conn)
    for title in ("寄最多的前 20 名", "未读最多的前 20 名"):
        assert section(text, title).count("@example.com") == 20


def test_hostile_or_broken_sender_cannot_inject_markdown(conn):
    add(conn, 1, '"![x](http://evil.example/p.png) | <img src=x>\n# hi" <a@example.com>')
    add(conn, 1, "")
    text = report.build(conn)
    assert "![x]" not in text and "<img" not in text.replace("\\<img", "")
    assert "\n# hi" not in text
    assert "（没有寄件人）" in text


def test_no_subject_or_body_and_warns_when_sync_incomplete(conn):
    add(conn, 1, "a@example.com")
    text = report.build(conn)
    assert "SUBJECT-TEXT" not in text and "BODY-TEXT" not in text
    assert "首次同步还没完成" in text
    conn.execute("INSERT INTO sync_state VALUES (true, now(), '1', now())")
    assert "首次同步还没完成" not in report.build(conn)


def test_empty_database_and_file_is_written(conn, tmp_path, monkeypatch):
    monkeypatch.setattr(report, "REPORT_DIR", tmp_path / "reports")
    path = report.write(conn)
    assert "收到 0 封" in path.read_text(encoding="utf-8")
