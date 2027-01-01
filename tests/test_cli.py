"""阶段 7：指令出错时给简短讯息，不印 traceback（里面可能有邮件内容）。"""
import os
import subprocess
import sys

import pytest
import requests

from mailpilot import config, ollama


def test_database_error_is_short_and_has_no_traceback():
    r = subprocess.run(
        [sys.executable, "-m", "mailpilot", "report"], cwd=config.ROOT,
        env=os.environ | {"POSTGRES_PASSWORD": "wrong"},
        capture_output=True, text=True, encoding="utf-8",
    )
    assert r.returncode == 1
    assert "数据库失败" in r.stderr
    assert "Traceback" not in r.stderr and "wrong" not in r.stderr


def test_missing_env_is_one_line_with_no_traceback(tmp_path):
    code = ("import sys; from mailpilot import config; config.dotenv_values = lambda _: {}; "
            "sys.argv = ['mailpilot', 'report']; import mailpilot.__main__")
    r = subprocess.run([sys.executable, "-c", code], cwd=config.ROOT, capture_output=True, text=True, encoding="utf-8",
                       env={k: v for k, v in os.environ.items() if k != "POSTGRES_PASSWORD"})
    assert r.returncode == 1 and ".env.example" in r.stderr and "Traceback" not in r.stderr


def test_every_example_belongs_to_a_category():
    settings = config.load()
    assert set(settings["label_examples"]) <= set(settings["categories"])


def test_model_that_fails_while_loading_is_tried_once_more(monkeypatch):
    replies = []

    def post(self, url, **_):
        r = requests.Response()
        r.status_code, r._content = replies.pop(0), b'{"message": {"content": "{}"}}'
        return r
    monkeypatch.setattr(requests.Session, "post", post)
    replies[:] = [500, 200]
    assert ollama._post({}, 1) == {"content": "{}"}
    replies[:] = [500, 500]
    with pytest.raises(requests.HTTPError):
        ollama._post({}, 1)
