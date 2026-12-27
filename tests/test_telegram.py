"""v2：Telegram 只发给自己、不泄露 token、同一错误只通知一次。不连网络。"""
import pytest
import requests

from mailpilot import telegram


@pytest.fixture
def api(monkeypatch):
    calls, answers = [], []

    class Response:
        status_code = 200
        def json(self): return {"ok": True, "result": []}

    def post(url, json, timeout):
        calls.append((url, json))
        answer = answers.pop(0) if answers else Response()
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(telegram.requests, "post", post)
    monkeypatch.setattr(telegram.time, "sleep", lambda _: None)
    settings = {"TELEGRAM_BOT_TOKEN": "SECRET", "TELEGRAM_CHAT_ID": "42"}
    real = telegram.config.secret
    monkeypatch.setattr(telegram.config, "secret",
                        lambda name: settings.get(name) if name.startswith("TELEGRAM") else real(name))
    return calls, answers, settings


def test_sends_only_to_own_chat_and_retries(api):
    calls, answers, _ = api
    answers.append(requests.ConnectionError("https://api.telegram.org/botSECRET/x"))
    assert telegram.send("hi")
    assert len(calls) == 2 and all(c[1]["chat_id"] == "42" for c in calls)


def test_failure_does_not_raise_or_leak_token(api, caplog, capsys):
    api[1].extend([requests.ConnectionError("https://api.telegram.org/botSECRET/x")] * 3)
    with caplog.at_level("DEBUG"):
        assert telegram.send("hi") is False
    assert "SECRET" not in caplog.text + str(capsys.readouterr())


def test_not_configured_sends_nothing(api):
    api[2].clear()
    assert telegram.send("hi") is False and not api[0]


def test_same_error_is_reported_once_until_success(api, conn):
    conn.execute("INSERT INTO sync_state (sync_start_date, last_history_id) VALUES (now(), '1')")
    telegram.report_error(conn, "gmail", "x")
    telegram.report_error(conn, "gmail", "x")
    assert len(api[0]) == 1
    telegram.report_error(conn, "auth", "y")
    telegram.clear_error(conn)
    telegram.report_error(conn, "auth", "y")
    assert len(api[0]) == 3


def test_failed_notice_is_tried_again_next_time(api, conn):
    conn.execute("INSERT INTO sync_state (sync_start_date, last_history_id) VALUES (now(), '1')")
    api[1].extend([requests.Timeout()] * 3)
    telegram.report_error(conn, "gmail", "x")
    telegram.report_error(conn, "gmail", "x")
    assert len(api[0]) == 4
