"""只会发送的 Telegram 通知，只发给自己的 chat ID。讯息只能是错误说明，不放邮件内容。"""
import time

import psycopg
import requests

from mailpilot import config
from mailpilot.log import log

ATTEMPTS = 3


def _call(method: str, **body) -> dict | None:
    """失败回传 None。绝不印出或记录例外原文：里面的网址含有 token。"""
    token = config.secret("TELEGRAM_BOT_TOKEN")
    if not token:
        return None
    for attempt in range(ATTEMPTS):
        if attempt:
            time.sleep(2 ** attempt)
        try:
            r = requests.post(f"https://api.telegram.org/bot{token}/{method}", json=body, timeout=15)
            if r.status_code == 200:
                return r.json()
            error = r.status_code
        except (requests.RequestException, ValueError) as e:
            error = type(e).__name__
        log.warning("telegram %s failed error=%s", method, error)
    return None


def send(text: str) -> bool:
    chat = config.secret("TELEGRAM_CHAT_ID")
    return bool(chat and _call("sendMessage", chat_id=chat, text=text))


def recent_chat_ids() -> list[int]:
    """设定时用：最近传讯息给这个 bot 的私人 chat ID。"""
    updates = (_call("getUpdates") or {}).get("result", [])
    chats = [u["message"]["chat"] for u in updates if "message" in u]
    return list(dict.fromkeys(c["id"] for c in chats if c["type"] == "private"))


def report_error(conn: psycopg.Connection, kind: str, text: str) -> None:
    """同一种错误只通知一次，直到成功执行过。"""
    try:
        row = conn.execute("SELECT notified_error FROM sync_state").fetchone()
        if row and row[0] == kind:
            return
        if send(f"mail-pilot：{text}"):
            conn.execute("UPDATE sync_state SET notified_error = %s", [kind])
    except psycopg.Error as e:
        log.warning("notify state failed error=%s", type(e).__name__)


def clear_error(conn: psycopg.Connection) -> None:
    conn.execute("UPDATE sync_state SET notified_error = NULL WHERE notified_error IS NOT NULL")
