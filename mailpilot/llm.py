"""选模型。真邮件只能用笔电的 Ollama；只有假邮件的数据库可以用 OpenRouter。"""
import json
import threading

import psycopg
import requests

from mailpilot import config, ollama

URL = "https://openrouter.ai/api/v1/chat/completions"
DEMO_DB = "mailpilot_demo"
FAKE_ID = "demo-"  # 真的 Gmail ID 是十六进位，不可能这样开头
spent = threading.local()  # 这个 thread 花了多少美元（usd），考试时比较费用用


class RealMailError(RuntimeError):
    """讯息可以直接给使用者看。"""


def only_fake_mail(conn: psycopg.Connection) -> bool:
    """不只看数据库的名字，也看里面的每一封信。"""
    total, fake = conn.execute(
        "SELECT count(*), count(*) FILTER (WHERE starts_with(gmail_id, %s)) FROM emails", [FAKE_ID]).fetchone()
    return conn.info.dbname == DEMO_DB and total == fake > 0


def name(provider: str) -> str:
    return f"{config.load()['llm']['api_model']}（OpenRouter）" if provider == "api" else f"{ollama.MODEL}（笔电）"


def advice(provider: str = "local") -> str:
    return ollama.advice() if provider == "local" else "OpenRouter 没有回应。请检查网络、.env 里的 OPENROUTER_API_KEY 和余额"


def ask(conn: psycopg.Connection, system: str, user: str, schema: dict, num_ctx: int,
        provider: str = "local") -> dict:
    """conn 是内容来源的数据库。失败时 raise requests.RequestException 或 ValueError。"""
    if provider == "local":
        return ollama.ask(system, user, schema, num_ctx=num_ctx, temperature=0)
    if provider != "api":
        raise RealMailError("没有这个模型来源")
    message = _post(conn, {
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
        "response_format": {"type": "json_schema", "json_schema": {
            "name": "result", "strict": True, "schema": schema | {"additionalProperties": False}}}})
    try:
        return json.loads(message["content"])
    except (KeyError, TypeError) as e:
        raise ValueError("模型回传的格式不对") from e


def chat(conn: psycopg.Connection, messages: list[dict], tools: list[dict], tool_choice: str | dict,
         provider: str = "local") -> dict:
    """agent 的一步：回传模型的讯息，里面写着它想用哪个工具。"""
    if provider == "local":  # Ollama 不能指定要用哪个工具，所以只把那个工具给它
        only = tool_choice["function"]["name"] if isinstance(tool_choice, dict) else None
        return ollama.chat(messages, [t for t in tools if only in (None, t["function"]["name"])], num_ctx=12288)
    if provider != "api":
        raise RealMailError("没有这个模型来源")
    return _post(conn, {"messages": messages, "tools": tools, "tool_choice": tool_choice})


def _post(conn: psycopg.Connection, body: dict) -> dict:
    """唯一会把内容送到 OpenRouter 的地方，每次送出前都检查。"""
    if not only_fake_mail(conn):
        raise RealMailError("这个数据库不是假邮件，不能送到 API，只能用笔电的模型")
    r = requests.post(URL, timeout=120, headers={"Authorization": f"Bearer {config.secret('OPENROUTER_API_KEY')}"}, json={
        "model": config.load()["llm"]["api_model"], "max_tokens": 4000,  # 不送 temperature：较新的模型不接受
        "reasoning": {"effort": "low"}, "provider": {"require_parameters": True}, **body})
    r.raise_for_status()
    try:
        reply = r.json()
        spent.usd = getattr(spent, "usd", 0) + (reply.get("usage", {}).get("cost") or 0)
        return reply["choices"][0]["message"]
    except (KeyError, IndexError, TypeError, AttributeError) as e:
        raise ValueError("模型回传的格式不对") from e
