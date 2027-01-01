"""Agent：假模型，不连网。"""
import json

import pytest
import requests

from mailpilot import agent, answer, llm, ollama, search, trust
from test_answer import NoNetwork, fill
from test_labeling import add
from test_search import Embedder


@pytest.fixture
def box(conn, monkeypatch):
    fill(conn, "demo-")  # demo-2 是敏感信
    monkeypatch.setattr(llm, "DEMO_DB", conn.info.dbname)
    monkeypatch.setattr(search, "_rerank", lambda *a: None)
    monkeypatch.setattr(trust, "find_orders", lambda *a: set())
    return conn


def script(monkeypatch, *steps):
    """每一步要呼叫的工具。回传模型每一步看到的讯息和 tool_choice。"""
    steps, seen = iter(steps), []

    def chat(conn, messages, tools, choice, provider):
        seen.append((json.dumps(messages, ensure_ascii=False), choice))
        name, args = next(steps)
        return {"role": "assistant", "tool_calls": [{"id": "x", "type": "function", "function": {
            "name": name, "arguments": args if isinstance(args, str) else json.dumps(args)}}]}
    monkeypatch.setattr(llm, "chat", chat)
    return seen


def final(**kwargs):
    return "final_answer", {"found": True, "answer": "RM 30", "sources": ["demo-0-0", "demo-1-0"]} | kwargs


def test_only_read_only_tools_exist(box):
    names = {t["function"]["name"] for t in agent.TOOLS}
    assert names == {"search_mail", "list_mails", "read_thread", "add_numbers", "final_answer"}
    box.execute("SET default_transaction_read_only = on")  # 数据库设成只读，每个工具仍然能用
    tools = agent.Tools(box, Embedder())
    assert "demo-0-0" in tools.run("search_mail", {"query": "invoice"})
    assert "demo-1-0" in tools.run("list_mails", {"sender": "shop"})
    assert "total RM 00" in tools.run("read_thread", {"mail_id": "demo-0-0"})
    assert tools.run("add_numbers", {"numbers": [0.1, 0.2, 112.75]}) == "113.05"


def test_several_steps_then_an_answer_with_sources_from_the_database(box, monkeypatch):
    seen = script(monkeypatch, ("list_mails", {"sender": "shop"}), ("add_numbers", {"numbers": [10, 20]}),
                  final(answer="RM 30 http://bad.example"))
    a = agent.ask(box, Embedder(), "total?")
    assert a.found and "RM 30" in a.text and "bad.example" not in a.text
    assert [h.sender for h in a.sources] == ["Shop0 <a@s0.example>", "Shop1 <a@s1.example>"]
    assert len(a.steps) == 2 and "total RM 10" in seen[1][0]
    assert all("Shop2" not in text for text, _ in seen)  # 敏感信没给模型看


def test_sensitive_mail_is_hidden_even_inside_a_thread(box):
    box.execute("UPDATE emails SET thread_id = 'demo-0' WHERE is_sensitive")
    tools = agent.Tools(box, Embedder())
    tools.run("list_mails", {"sender": "shop0"})
    assert "Shop2" not in tools.run("read_thread", {"mail_id": "demo-0-0"})


@pytest.mark.parametrize("name, args", [
    ("send_mail", {}), ("search_mail", {}), ("search_mail", {"query": 5}), ("list_mails", {}),
    ("list_mails", {"since": "yesterday"}), ("read_thread", {"mail_id": "demo-0-0"}),
    ("add_numbers", {"numbers": ["x"]}), ("add_numbers", {"numbers": []}), ("search_mail", [1])])
def test_bad_tool_calls_are_refused(box, name, args):
    with pytest.raises(agent.ToolError):
        agent.Tools(box, Embedder()).run(name, args)


def test_unseen_sources_are_sent_back_and_bad_json_does_not_crash(box, monkeypatch):
    seen = script(monkeypatch, final(), ("list_mails", "{"), ("list_mails", {"sender": "shop"}), final())
    assert agent.ask(box, Embedder(), "total?").found
    assert "ids of emails you have seen" in seen[1][0] and "must be JSON" in seen[2][0]


def test_stops_after_the_limit_and_must_answer_on_the_last_step(box, monkeypatch):
    seen = script(monkeypatch, *[("list_mails", {"sender": "shop"})] * 50)
    a = agent.ask(box, Embedder(), "total?")
    assert not a.found and a.text == answer.NOT_FOUND and len(seen) == agent.MAX_STEPS
    assert seen[-1][1]["function"]["name"] == "final_answer"


def test_agent_never_sends_real_mail(box, monkeypatch):
    monkeypatch.setattr(llm, "requests", NoNetwork)
    add(box, "18c2f0a1b2c3d4e5", "Real <a@real.example>", "real", body="real")
    with pytest.raises(llm.RealMailError):
        agent.ask(box, Embedder(), "total?")


def test_model_failure_lists_the_mail_seen(box, monkeypatch):
    def chat(*args):
        raise requests.ConnectionError
    monkeypatch.setattr(llm, "chat", chat)
    assert agent.ask(box, Embedder(), "total?").failed


def test_checker_blocks_a_mail_before_the_model_sees_it(box, monkeypatch):
    monkeypatch.setattr(trust, "find_orders", lambda conn, blocks, provider: {n for n, b in enumerate(blocks, 1) if "Shop0" in b})
    tools = agent.Tools(box, Embedder())
    shown = tools.run("list_mails", {"sender": "shop"})
    assert "Shop0" not in shown and "Shop1" in shown and "demo-0-0" in tools.blocked and "demo-0-0" not in tools.seen


def test_local_agent_uses_ollama_and_is_reminded_to_use_a_tool(box, monkeypatch):
    add(box, "18c2f0a1b2c3d4e5", "Shop9 <a@s9.example>", "real", body="total RM 90")  # 真邮件也可以，因为不离开笔电
    box.execute("UPDATE emails SET body_clean = body_text")
    monkeypatch.setattr(llm, "requests", NoNetwork)
    replies = iter([{"content": "It is RM 90"},
                    {"content": "", "tool_calls": [{"function": {"name": "list_mails", "arguments": {"sender": "shop9"}}}]},
                    {"content": "", "tool_calls": [{"function": {"name": "final_answer", "arguments": {
                        "found": True, "answer": "RM 90", "sources": ["18c2f0a1b2c3d4e5-0"]}}}]}])
    sent = []
    monkeypatch.setattr(ollama, "_post", lambda body, timeout: sent.append(body) or next(replies))
    a = agent.ask(box, Embedder(), "total?", provider="local")
    assert a.found and a.text == "RM 90" and "Use a tool" in sent[1]["messages"][-1]["content"]
    assert sent[2]["messages"][-1]["tool_name"] == "list_mails" and "RM 90" in sent[2]["messages"][-1]["content"]
