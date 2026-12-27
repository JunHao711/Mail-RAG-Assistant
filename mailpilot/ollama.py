"""只连笔电本机的 Ollama。真邮件只能用这里的模型，所以网址和模型写死，也不走系统的 proxy。"""
import json

import requests

URL = "http://127.0.0.1:11434/api/chat"
MODEL = "gpt-oss:20b"


def ask(system: str, user: str, schema: dict, num_ctx: int, temperature: float, timeout: int = 300) -> dict:
    """连不上或模型出错时 raise requests.RequestException；回传的不是 JSON 时 raise ValueError。"""
    with requests.Session() as session:
        session.trust_env = False
        r = session.post(URL, timeout=timeout, json={
            "model": MODEL, "stream": False, "think": "low", "format": schema,
            "options": {"num_ctx": num_ctx, "temperature": temperature},
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]})
    r.raise_for_status()
    try:
        return json.loads(r.json()["message"]["content"])
    except (KeyError, TypeError) as e:
        raise ValueError("模型回传的格式不对") from e
