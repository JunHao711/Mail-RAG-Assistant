"""Gmail 模块：读取，和加/移除 AI/ label。用假 session，不连 Google。"""
import re

import pytest
import requests
from google.auth.exceptions import RefreshError

from mailpilot import auth, config, gmail


class Response:
    def __init__(self, status=200, body=None, reason=None):
        self.status_code = status
        self._body = body if reason is None else {
            "error": {"errors": [{"reason": reason}], "message": "PRIVATE-TEXT"}
        }

    def json(self):
        if self._body is None:
            raise ValueError("not json")
        return self._body


class Session:
    """只有 get 和 post；模块若用 put/delete 等会直接 AttributeError。"""

    def __init__(self, *results):
        self.results = list(results)
        self.calls = []

    def get(self, url, params, timeout):
        self.calls.append((url, dict(params)))
        return self._next()

    def post(self, url, json, timeout):
        self.calls.append((url, json))
        return self._next()

    def _next(self):
        result = self.results.pop(0)
        if isinstance(result, Exception):
            raise result
        return result


@pytest.fixture(autouse=True)
def sleeps(monkeypatch):
    slept = []
    monkeypatch.setattr(gmail.time, "sleep", slept.append)
    return slept


def test_only_read_and_mp_label_methods_exist():
    public = {n for n in vars(gmail.Gmail) if not n.startswith("_")}
    assert public == {"profile", "list_ids", "message", "attachment", "message_labels", "history",
                      "our_labels", "create_our_label", "change_our_labels"}


def test_gmail_is_called_from_one_module_without_put_or_delete():
    for path in (config.ROOT / "mailpilot").glob("**/*.py"):
        source = path.read_text(encoding="utf-8")
        if path.name == "gmail.py":
            assert not re.search(r"\.(put|patch|delete|request)\(", source)
            assert len(re.findall(r"\.post\(", source)) == 1  # 只有经过 _post 检查的那一处
        else:
            assert "gmail.googleapis.com" not in source
            assert "AuthorizedSession" not in source


def test_attachments_are_only_downloaded():
    s = Session(Response(body={"messages": [{"id": "a"}]}), Response(body={"data": "eA"}))
    g = gmail.Gmail(s)
    assert list(g.list_ids(1, attachments=True)) == ["a"]
    assert g.attachment("a", "att") == "eA"
    assert "has:attachment" in s.calls[0][1]["q"] and s.calls[1][0] == gmail.BASE + "messages/a/attachments/att"


def test_list_ids_follows_pages_and_excludes_drafts():
    s = Session(
        Response(body={"messages": [{"id": "a"}, {"id": "b"}], "nextPageToken": "p2"}),
        Response(body={"messages": [{"id": "c"}]}),
    )
    assert list(gmail.Gmail(s).list_ids(123)) == ["a", "b", "c"]
    assert s.calls[0][1]["q"] == "after:123 -in:drafts"
    assert "includeSpamTrash" not in s.calls[0][1]
    assert s.calls[1][1]["pageToken"] == "p2"


def test_empty_mailbox():
    assert list(gmail.Gmail(Session(Response(body={}))).list_ids(1)) == []


@pytest.mark.parametrize(
    "failure",
    [Response(429), Response(503), Response(403, reason="userRateLimitExceeded"),
     requests.ConnectionError(), requests.Timeout(), RefreshError("x", retryable=True)],
)
def test_temporary_failure_is_retried(failure):
    s = Session(failure, Response(body={"historyId": "9"}))
    assert gmail.Gmail(s).profile() == {"historyId": "9"}


def test_gives_up_after_max_attempts_with_growing_waits(sleeps):
    s = Session(*[Response(500)] * gmail.MAX_ATTEMPTS)
    with pytest.raises(gmail.GmailError) as e:
        gmail.Gmail(s).profile()
    assert e.value.status == 500
    waits = [w for w in sleeps if w >= 1]
    assert len(waits) == 6 and waits == sorted(waits) and sum(waits) >= 63


def test_permanent_error_not_retried_and_body_not_leaked():
    s = Session(Response(403, reason="accessNotConfigured"))
    with pytest.raises(gmail.GmailError) as e:
        gmail.Gmail(s).profile()
    assert len(s.calls) == 1
    assert e.value.reason == "accessNotConfigured"
    assert "PRIVATE-TEXT" not in str(e.value)


def test_expired_history_raises_not_found():
    with pytest.raises(gmail.NotFound):
        list(gmail.Gmail(Session(Response(404, reason="notFound"))).history("1"))


def test_revoked_authorization_stops():
    s = Session(RefreshError("invalid_grant", retryable=False))
    with pytest.raises(auth.AuthError, match="重新授权"):
        gmail.Gmail(s).profile()


def test_requests_are_paced_below_quota(monkeypatch, sleeps):
    monkeypatch.setattr(gmail.time, "monotonic", lambda: 1000.0)
    client = gmail.Gmail(Session(*[Response(body={})] * 3))
    for i in range(3):
        client.message(str(i))
    per = 60 / gmail.UNITS_PER_SECOND
    assert sleeps == pytest.approx([0, per, 2 * per])


@pytest.mark.parametrize("path", [
    "messages/send", "drafts", "drafts/send", "messages/a/trash", "messages/a/untrash", "messages/batchDelete",
    "messages/batchModify", "messages/import", "messages/insert", "messages", "threads/a/modify", "threads/a/trash",
    "labels/x", "settings/filters", "messages/a/modify/../trash", "messages/a/modify\n", "watch",
])
def test_sending_deleting_and_everything_else_is_refused(path):
    s = Session()
    with pytest.raises(ValueError):
        gmail.Gmail(s)._post(path, 1, {})
    assert not s.calls


def label_client(*more):
    return gmail.Gmail(s := Session(Response(body={"labels": [
        {"id": "L1", "name": "AI/推广", "type": "user"}, {"id": "L2", "name": "Mine", "type": "user"},
        {"id": "INBOX", "name": "INBOX", "type": "system"}, {"id": "TRASH", "name": "TRASH", "type": "system"},
    ]}), *more)), s


def test_only_mp_labels_can_be_changed():
    client, s = label_client(Response(body={"labelIds": ["INBOX", "L1"]}))
    with pytest.raises(ValueError):
        client.change_our_labels("m", add=["L1"])  # 还没读过 label 清单
    assert client.our_labels() == {"L1": "推广"}
    for bad in ("L2", "INBOX", "TRASH", "SPAM", "UNREAD"):
        with pytest.raises(ValueError):
            client.change_our_labels("m", add=[bad])
        with pytest.raises(ValueError):
            client.change_our_labels("m", remove=[bad])
    assert client.change_our_labels("m", add=["L1"]) == ["INBOX", "L1"]
    assert s.calls[1:] == [(gmail.BASE + "messages/m/modify", {"addLabelIds": ["L1"], "removeLabelIds": []})]


def test_created_labels_always_have_the_prefix():
    s = Session(Response(body={}))
    gmail.Gmail(s).create_our_label("账单")
    assert s.calls == [(gmail.BASE + "labels", {"name": "AI/账单"})]


def test_readonly_token_asks_to_authorize_again():
    client, _ = label_client(Response(403, reason="insufficientPermissions"))
    client.our_labels()
    with pytest.raises(auth.AuthError, match="重新授权"):
        client.change_our_labels("m", add=["L1"])
