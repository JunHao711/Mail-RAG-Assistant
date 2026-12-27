"""v1 统计报告。只读数据库；内容含真实寄件人，所以只写进 reports/（不进 Git）。"""
import datetime as dt
import re
from collections import Counter
from email.utils import parseaddr
from pathlib import Path

import psycopg

from mailpilot import config

REPORT_DIR = config.ROOT / "reports"
TOP = 20
CATEGORIES = {
    "CATEGORY_PERSONAL": "Primary（主要）",
    "CATEGORY_PROMOTIONS": "Promotions（促销）",
    "CATEGORY_SOCIAL": "Social（社交）",
    "CATEGORY_UPDATES": "Updates（更新）",
    "CATEGORY_FORUMS": "Forums（论坛）",
}


def _address(sender: str) -> tuple[str, str]:
    """(名称, 小写地址)。解析不了就用整段原文当地址。"""
    name, address = parseaddr(sender)
    return name, (address or sender).strip().lower() or "（没有寄件人）"


def _safe(text: str) -> str:
    """寄件人名称由对方决定：转义，避免在预览时变成链接、外部图片或弄乱表格。"""
    return re.sub(r"([\\`*_\[\]<>!|#&])", r"\\\1", " ".join(text.split()))


def _table(header: list[str], rows: list[list]) -> list[str]:
    if not rows:
        return ["（没有资料）", ""]
    lines = [header, ["---"] * len(header), *rows]
    return ["| " + " | ".join(map(str, line)) + " |" for line in lines] + [""]


def build(conn: psycopg.Connection) -> str:
    rows = conn.execute(
        "SELECT sender, labels, is_read, date FROM emails WHERE NOT is_sent ORDER BY date"
    ).fetchall()
    sent = conn.execute("SELECT count(*) FROM emails WHERE is_sent").fetchone()[0]
    state = conn.execute("SELECT last_sync_at FROM sync_state").fetchone()

    total, unread, names, categories = Counter(), Counter(), {}, Counter()
    for sender, labels, is_read, _ in rows:
        name, address = _address(sender)
        total[address] += 1
        unread[address] += not is_read
        if name:
            names[address] = name  # 依日期排序，所以留下最新的名称
        categories.update([c for c in CATEGORIES if c in labels] or ["none"])

    def line(rank: int, address: str) -> list:
        n, u = total[address], unread[address]
        return [rank, _safe(names.get(address, "")), _safe(address), n, u, f"{u / n:.0%}"]

    def ranking(counter: Counter) -> list[list]:
        order = sorted((a for a in counter if counter[a]), key=lambda a: (-counter[a], a))
        return [line(i, a) for i, a in enumerate(order[:TOP], 1)]

    out = ["# mail-pilot v1 统计报告", ""]
    if not (state and state[0]):
        out += ["> **首次同步还没完成，数字不完整。**", ""]
    else:
        out += [f"资料更新到：{state[0].astimezone():%Y-%m-%d %H:%M}", ""]
    if rows:
        out += [f"收到的信范围：{rows[0][3].astimezone():%Y-%m-%d} 到 {rows[-1][3].astimezone():%Y-%m-%d}", ""]
    out += [f"收到 {len(rows)} 封（未读 {unread.total()} 封，来自 {len(total)} 个寄件人），寄出 {sent} 封。",
            "以下都只算收到的信，以 email 地址区分寄件人。", ""]

    header = ["#", "名称", "地址", "总数", "未读", "未读比例"]
    out += [f"## 寄最多的前 {TOP} 名", ""] + _table(header, ranking(total))
    out += ["## Gmail 内建类别", ""]
    out += _table(["类别", "数量", "比例"], [
        [label, categories[key], f"{categories[key] / len(rows):.0%}"]
        for key, label in [*CATEGORIES.items(), ("none", "没有类别")] if rows])
    out += [f"## 未读最多的前 {TOP} 名", ""] + _table(header, ranking(unread))
    return "\n".join(out)


def write(conn: psycopg.Connection) -> Path:
    REPORT_DIR.mkdir(exist_ok=True)
    path = REPORT_DIR / f"v1-{dt.date.today()}.md"
    path.write_text(build(conn), encoding="utf-8")
    return path
