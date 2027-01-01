"""只连笔电本机的 Ollama。真邮件只能用这里的模型，所以网址和模型写死，也不走系统的 proxy。"""
import json

import requests

URL = "http://127.0.0.1:11434/api/chat"
MODEL = "gpt-oss:20b"


def ask(system: str, user: str, schema: dict, num_ctx: int, temperature: float, timeout: int = 300) -> dict:
    """连不上或模型出错时 raise requests.RequestException；回传的不是 JSON 时 raise ValueError。"""
    message = _post({"think": "low", "format": schema, "options": {"num_ctx": num_ctx, "temperature": temperature},
                     "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]}, timeout)
    try:
        return json.loads(message["content"])
    except (KeyError, TypeError) as e:
        raise ValueError("模型回传的格式不对") from e


def chat(messages: list[dict], tools: list[dict], num_ctx: int) -> dict:
    """agent 的一步。messages 和回传的讯息都用 OpenAI 的格式：参数是 JSON 文字，工具的结果用 id 对应。"""
    names, sent = {}, []
    for m in messages:
        if m["role"] == "tool":
            m = {"role": "tool", "tool_name": names[m["tool_call_id"]], "content": m["content"]}
        elif m.get("tool_calls"):
            names |= {c["id"]: c["function"]["name"] for c in m["tool_calls"]}
            m = m | {"tool_calls": [{"function": {"name": c["function"]["name"], "arguments": _object(c["function"]["arguments"])}}
                                    for c in m["tool_calls"]]}
        sent.append(m)
    message = _post({"think": "low", "tools": tools, "options": {"num_ctx": num_ctx, "temperature": 0}, "messages": sent}, 300)
    return {"role": "assistant", "content": message.get("content", ""), "tool_calls": [
        {"id": f"{len(messages)}-{n}", "type": "function", "function": {
            "name": c["function"]["name"], "arguments": json.dumps(c["function"].get("arguments") or {}, ensure_ascii=False)}}
        for n, c in enumerate(message.get("tool_calls") or [])]}


def _object(text: str) -> dict:
    try:
        value = json.loads(text or "{}")
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def _post(body: dict, timeout: int) -> dict:
    with requests.Session() as session:
        session.trust_env = False
        r = session.post(URL, timeout=timeout, json={"model": MODEL, "stream": False, **body})
    r.raise_for_status()
    try:
        return r.json()["message"]
    except (KeyError, TypeError) as e:
        raise ValueError("模型回传的格式不对") from e
