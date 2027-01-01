import os

import pytest
import requests

from mailpilot import db, ollama, translate


NAME = "mailpilot_test" + os.environ.get("MAILPILOT_TEST_SUFFIX", "")  # 几组测试同时跑时，各用一个数据库


@pytest.fixture(autouse=True)
def no_translation(request, monkeypatch):
    """测试不下载、不载入翻译模型；要用真的就标 real_translation。"""
    if "real_translation" not in request.keywords:
        monkeypatch.setattr(translate, "to_english", lambda text: "")


@pytest.fixture(autouse=True)
def no_ollama(monkeypatch):
    """测试不碰真的模型。"""
    def ask(*args, **kwargs):
        raise requests.ConnectionError
    monkeypatch.setattr(ollama, "ask", ask)
    monkeypatch.setattr(ollama, "advice", lambda: "请打开 Ollama")


@pytest.fixture
def conn():
    with db.connect("postgres") as admin:
        if not admin.execute("SELECT 1 FROM pg_database WHERE datname = %s", [NAME]).fetchone():
            admin.execute(f"CREATE DATABASE {NAME}")
    with db.connect(NAME) as c:
        c.execute("DROP TABLE IF EXISTS emails, sync_state, sync_failures, labeled_threads, mail_vectors, sender_labels, classifications, action_log, chunks, attachments, eval_questions")
        db.create_tables(c)
        yield c
