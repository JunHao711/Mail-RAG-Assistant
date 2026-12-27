"""阶段 4、5：解析、首次同步、增量同步。假邮件 + 独立的测试数据库 mailpilot_test。"""
import base64
import datetime as dt
from collections import Counter

import pytest

from conftest import NAME
from mailpilot import db, log, sync
from mailpilot.gmail import GmailError, NotFound
from mailpilot.parse import html_to_text, parse
from mailpilot.sensitive import is_sensitive


def part(mime, text, charset="utf-8", **extra):
    data = base64.urlsafe_b64encode(text.encode(charset)).decode().rstrip("=")
    return {"mimeType": mime, "body": {"data": data},
            "headers": [{"name": "Content-Type", "value": f"{mime}; charset={charset}"}], **extra}


def multi(kind, *parts):
    return {"mimeType": f"multipart/{kind}", "headers": [], "parts": list(parts)}


def mail(gmail_id="m1", payload=None, labels=("INBOX", "UNREAD"), **headers):
    payload = payload or part("text/plain", "你好 hello")
    fields = {"From": "Shop <shop@example.com>", "To": "me@example.com", "Subject": "Hi"} | headers
    payload["headers"] = payload["headers"] + [
        {"name": k.replace("_", "-"), "value": v} for k, v in fields.items()]
    return {"id": gmail_id, "threadId": "t1", "labelIds": list(labels),
            "internalDate": "1760000000000", "payload": payload}


class FakeGmail:
    def __init__(self, messages):
        self.messages = {m["id"]: m for m in messages}
        self.errors = {}
        self.fetched = []
        self.pages = []  # history 的回应；也可以是 exception
        self.since = []
        self.history_id = "100"

    def profile(self):
        return {"historyId": self.history_id}

    def history(self, start):
        self.since.append(start)
        if isinstance(self.pages, Exception):
            raise self.pages
        yield from self.pages

    def message_labels(self, gmail_id):
        if gmail_id in self.errors:
            raise self.errors[gmail_id]
        if gmail_id not in self.messages:
            raise NotFound(404, "notFound")
        return self.messages[gmail_id]["labelIds"]

    def list_ids(self, after_epoch):
        yield from self.messages

    def message(self, gmail_id):
        self.fetched.append(gmail_id)
        if gmail_id in self.errors:
            raise self.errors[gmail_id]
        if gmail_id not in self.messages:
            raise NotFound(404, "notFound")
        return self.messages[gmail_id]


def ids(conn):
    return [r[0] for r in conn.execute("SELECT gmail_id FROM emails ORDER BY 1")]


# --- 解析 ---

def test_parse_fields_and_headers():
    row = parse(mail(labels=["SENT"], Cc="b@example.com", Auto_Submitted="auto-replied",
                     Precedence="bulk", In_Reply_To="<1>", References="<0> <1>",
                     List_Unsubscribe="<https://x.example>"))
    assert row["body_text"] == "你好 hello"
    assert row["recipients"] == "me@example.com, b@example.com"
    assert row["is_sent"] and row["is_read"]
    assert (row["auto_submitted"], row["precedence"], row["in_reply_to"],
            row["references_header"], row["list_unsubscribe"]) == (
        "auto-replied", "bulk", "<1>", "<0> <1>", "<https://x.example>")


def test_alternative_prefers_plain_text_but_falls_back_to_html():
    html = part("text/html", "<style>x{}</style><p>账单&nbsp;RM&#49;0</p><p>Bye</p>")
    assert parse(mail(payload=multi("alternative", html, part("text/plain", "plain"))))["body_text"] == "plain"
    assert parse(mail(payload=multi("alternative", part("text/plain", " \n"), html)))["body_text"] == "账单 RM10\n\nBye"


def test_attachment_is_not_body():
    body = multi("mixed", part("text/plain", "body"), part("text/plain", "SECRET", filename="a.txt"))
    assert parse(mail(payload=body))["body_text"] == "body"


def test_other_charset_nul_and_encoded_subject():
    row = parse(mail(payload=part("text/plain", "帐单\x00", "gb18030"), Subject="=?utf-8?B?5biQ5Y2V?="))
    assert row["body_text"] == "帐单" and row["subject"] == "帐单"


def test_html_with_unclosed_tags():
    assert html_to_text("<html><head><meta charset=x><body><div>A<br>B") == "A\nB"


@pytest.mark.parametrize("subject", [
    "您的验证码是 123456", "【银行】動態密碼", "Your OTP", "Your verification code",
    "Reset your password", "123456 is your Example code", "Sign-in link for Example",
    "Please verify your email", "Kod pengesahan anda", "Tetapkan semula kata laluan",
    "Sahkan akaun anda", "ＯＴＰ 登录", "重设密码", "登录链接", "Your TAC number"])
def test_sensitive(subject):
    assert is_sensitive(subject, "a@example.com")


@pytest.mark.parametrize("subject", [
    "Interview invitation", "十一月账单", "Weekly newsletter", "Contact us", "课程通知",
    "Bil elektrik bulan November", "Jemputan temu duga"])
def test_not_sensitive(subject):
    assert not is_sensitive(subject, "a@example.com")


def test_sensitive_by_sender():
    assert is_sensitive("Hello", "Example <otp@example.com>")


# --- 首次同步 ---

def change(kind, gmail_id, *labels):
    return {kind: [{"message": {"id": gmail_id}, "labelIds": list(labels)}]}


def page(history_id, *records):
    return {"historyId": history_id, "history": list(records)}


def state(conn):
    return conn.execute("SELECT last_history_id, last_sync_at FROM sync_state").fetchone()


def synced(conn, *messages):
    g = FakeGmail(messages)
    sync.sync(conn, g, 2)
    g.fetched.clear()
    return g


def test_second_sync_fetches_nothing(conn):
    g = synced(conn, mail("a"), mail("b"))
    assert ids(conn) == ["a", "b"]
    assert sync.sync(conn, g, 2) == Counter()
    assert g.fetched == []


def test_interrupted_first_sync_resumes_without_refetching(conn):
    g = FakeGmail([mail("a"), mail("b"), mail("c")])
    g.errors["b"] = KeyboardInterrupt()
    with pytest.raises(KeyboardInterrupt):
        sync.sync(conn, g, 2)
    start = conn.execute("SELECT sync_start_date FROM sync_state").fetchone()
    assert ids(conn) == ["a"] and state(conn)[1] is None
    g.errors.clear()
    g.fetched.clear()
    g.history_id = "999"  # 必须保留第一次记下的 100
    assert sync.sync(conn, g, 2) == Counter(saved=2)
    assert g.fetched == ["b", "c"] and ids(conn) == ["a", "b", "c"]
    assert g.since == ["100"]
    assert conn.execute("SELECT sync_start_date FROM sync_state").fetchone() == start


def test_changes_during_first_sync_are_caught_up(conn):
    g = FakeGmail([mail("a")])
    g.messages["new"] = mail("new")
    g.list_ids = lambda _: iter(["a"])  # 列清单时 new 还没到
    g.pages = [page("105", change("messagesAdded", "new"))]
    sync.sync(conn, g, 2)
    assert ids(conn) == ["a", "new"] and state(conn)[0] == "105"


def test_bad_message_is_skipped_and_retries_are_limited(conn):
    broken = mail("b")
    del broken["payload"]
    g = FakeGmail([mail("a"), broken, mail("c")])
    for _ in range(10):
        sync.sync(conn, g, 2)
    assert ids(conn) == ["a", "c"]
    assert conn.execute("SELECT gmail_id, error_type, attempts FROM sync_failures").fetchall() == [
        ("b", "KeyError", sync.MAX_ATTEMPTS)]


def test_stops_after_three_consecutive_api_failures_then_recovers(conn):
    g = FakeGmail([mail(i) for i in "abcde"])
    g.errors = {i: GmailError(503, "backendError") for i in "bcde"}
    for _ in range(sync.MAX_ATTEMPTS + 1):  # 断线再多次也不会放弃这些信
        with pytest.raises(sync.SyncError, match="接着跑"):
            sync.sync(conn, g, 2)
    assert g.fetched[:4] == ["a", "b", "c", "d"]
    g.errors.clear()
    sync.sync(conn, g, 2)
    assert ids(conn) == list("abcde")
    assert conn.execute("SELECT count(*) FROM sync_failures").fetchone()[0] == 0


def test_deleted_spam_trash_and_draft_not_stored(conn):
    g = FakeGmail([mail("a"), mail("b", labels=["SPAM"]), mail("c", labels=["TRASH"]),
                   mail("d", labels=["DRAFT"]), mail("e")])
    g.errors["e"] = NotFound(404, "notFound")
    assert sync.sync(conn, g, 2) == Counter(saved=1, skipped=4)
    assert ids(conn) == ["a"]


def test_two_syncs_cannot_run_together(conn):
    with db.connect(NAME) as other:
        other.execute("SELECT pg_advisory_lock(711)")
        with pytest.raises(sync.SyncError, match="正在执行"):
            sync.sync(conn, FakeGmail([]), 2)


def test_start_date_handles_leap_day():
    leap = dt.datetime(2028, 2, 29, 15, tzinfo=dt.timezone.utc)
    assert sync.start_date(leap, 2) == dt.datetime(2026, 2, 28, tzinfo=dt.timezone.utc)


# --- 增量同步 ---

def test_new_mail_label_change_and_delete(conn):
    g = synced(conn, mail("read"), mail("gone"), mail("trashed"))
    g.messages["read"]["labelIds"] = ["INBOX"]
    g.messages["trashed"]["labelIds"] = ["TRASH"]
    del g.messages["gone"]
    g.messages["new"] = mail("new")
    g.pages = [page("200", change("labelsRemoved", "read", "UNREAD"), change("messagesDeleted", "gone")),
               page("201", change("labelsAdded", "trashed", "TRASH"), change("messagesAdded", "new"))]
    assert sync.sync(conn, g, 2) == Counter(saved=1, updated=1, deleted=2)
    assert ids(conn) == ["new", "read"]
    assert g.fetched == ["new"]
    assert conn.execute("SELECT is_read FROM emails WHERE gmail_id='read'").fetchone()[0]
    assert state(conn)[0] == "200"


def test_restored_from_spam_is_fetched_but_other_unknown_mail_is_not(conn):
    g = synced(conn)
    g.messages |= {"back": mail("back"), "old": mail("old")}
    g.pages = [page("200", change("labelsRemoved", "back", "SPAM"),
                    change("labelsRemoved", "old", "UNREAD"))]
    sync.sync(conn, g, 2)
    assert ids(conn) == ["back"] and g.fetched == ["back"]


def test_mail_before_start_date_is_not_stored(conn):
    g = synced(conn)
    g.messages["old"] = mail("old") | {"internalDate": "1000000000000"}
    g.pages = [page("200", change("messagesAdded", "old"))]
    assert sync.sync(conn, g, 2) == Counter(skipped=1)
    assert ids(conn) == []


def test_crash_does_not_advance_history(conn):
    g = synced(conn)
    g.messages |= {"a": mail("a"), "b": mail("b")}
    g.pages = [page("200", change("messagesAdded", "a"), change("messagesAdded", "b"))]
    g.errors["b"] = KeyboardInterrupt()
    with pytest.raises(KeyboardInterrupt):
        sync.sync(conn, g, 2)
    assert state(conn)[0] == "100"
    g.errors.clear()
    sync.sync(conn, g, 2)
    assert ids(conn) == ["a", "b"] and state(conn)[0] == "200"


def test_expired_history_realigns_without_duplicates_or_wrong_deletes(conn):
    g = synced(conn, mail("keep"), mail("gone"), mail("unlisted"))
    del g.messages["gone"]
    g.messages["new"] = mail("new")
    g.messages["keep"]["labelIds"] = ["INBOX"]
    g.list_ids = lambda _: iter(["keep", "new"])  # unlisted 还在 Gmail，只是清单漏了
    g.pages = NotFound(404, "notFound")
    g.history_id = "500"
    assert sync.sync(conn, g, 2) == Counter(saved=1, updated=1, deleted=1, unchanged=1)
    assert ids(conn) == ["keep", "new", "unlisted"]
    assert state(conn)[0] == "500"


def test_sensitive_flag_follows_rule_changes(conn):
    g = synced(conn, mail("a", Subject="Kata laluan anda"), mail("b"))
    conn.execute("UPDATE emails SET is_sensitive = NOT is_sensitive")
    sync.sync(conn, g, 2)
    assert conn.execute("SELECT is_sensitive FROM emails ORDER BY gmail_id").fetchall() == [
        (True,), (False,)]


def test_compare_counts_missing_and_extra(conn):
    with pytest.raises(sync.SyncError, match="先执行 sync"):
        sync.compare(conn, FakeGmail([]))
    g = synced(conn, mail("a"), mail("b"))
    assert sync.compare(conn, g) == {"gmail": 2, "stored": 2, "missing": 0, "extra": 0}
    del g.messages["a"]
    g.messages |= {"c": mail("c"), "d": mail("d")}
    assert sync.compare(conn, g) == {"gmail": 3, "stored": 2, "missing": 2, "extra": 1}


# --- 本机 log ---

def test_log_has_ids_but_no_content_and_old_files_removed(conn, tmp_path, monkeypatch):
    monkeypatch.setattr(log, "LOG_DIR", tmp_path)
    today = dt.date.today()
    for days in (30, 31):
        (tmp_path / f"{today - dt.timedelta(days=days)}.log").write_text("x")
    (tmp_path / "other.log").write_text("x")
    log.setup(30)
    broken = mail("broken-id", Subject="PRIVATE-SUBJECT", From="private@example.com")
    broken["internalDate"] = "PRIVATE-DATE"
    sync.sync(conn, FakeGmail([broken]), 2)
    log.log.handlers[0].close()
    text = (tmp_path / f"{today}.log").read_text(encoding="utf-8")
    assert "broken-id" in text and "ValueError" in text
    assert "private" not in text.lower()
    assert {p.stem for p in tmp_path.glob("*.log")} == {
        str(today), str(today - dt.timedelta(days=30)), "other"}


def test_label_changes_already_known_locally_are_not_fetched_again():
    stored = {"a": {"INBOX", "L1"}, "b": {"INBOX", "L1"}, "c": {"INBOX"}, "d": {"L1"}}
    def change(gmail_id, *labels):
        return {"message": {"id": gmail_id}, "labelIds": list(labels)}
    gmail = FakeGmail([])
    gmail.pages = [{"historyId": "9", "history": [
        {"labelsAdded": [change("a", "L1"), change("b", "L1"), change("c", "L2")]},  # c 是使用者加的
        {"labelsRemoved": [change("b", "L1"), change("a", "UNREAD"), change("d", "INBOX")]},  # b 后来被拿掉
    ]}]
    assert sync._changed_ids(gmail, "1", stored) == ({"c": None, "b": None}, "9")
