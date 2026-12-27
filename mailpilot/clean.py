"""清理正文：去掉重复引用和签名，网址只留域名。原文仍在 body_text。"""
import re

import psycopg

_INVISIBLE = re.compile("[\u00ad\u034f\u061c\u115f\u200b-\u200f\u202a-\u202e\u2060-\u2064\ufeff]")
_URL = re.compile(r"<?https?://([A-Za-z0-9.\-]+)[!-=?-~]*>?")
_ATTRIBUTION = re.compile(r"On\b.{5,250}\bwrote:|Pada\b.{5,250}\bmenulis:", re.I)
_ATTRIBUTION_ZH = re.compile(r".{0,250}\d.{0,250}(写道|寫道)[:：]")  # 没有固定开头，所以只看单独一行
_ORIGINAL = re.compile(r"-{2,}\s*(original message|原始邮件|原始郵件|mesej asal)\s*-{2,}", re.I)
_FROM = re.compile(r"\*?(from|发件人|寄件者|daripada)\*?\s*[:：]", re.I)
_SENT = re.compile(r"\*?(sent|date|发送时间|發送時間|日期|寄件日期|dihantar|tarikh)\*?\s*[:：]", re.I)
_FORWARD = re.compile(r"\s*(fwd?|转发|轉寄)\s*[:：]", re.I)
_MOBILE = re.compile(r"(sent from my |get outlook for |发自我的|從我的.{1,20}傳送|dihantar daripada )", re.I)
MAX_SIGNATURE_LINES = 10
MAX_SIGNATURE_CHARS = 300  # 有些信用 -- 当分隔线，后面是正文


def _cut_quotes(lines: list[str], forwarded: bool) -> list[str]:
    for i, line in enumerate(lines):
        if not forwarded:  # 转寄的内容不是重复引用，要留着
            if _ORIGINAL.fullmatch(line):
                return lines[:i]
            if _FROM.match(line) and any(_SENT.match(x) for x in lines[i + 1:i + 5]):
                return lines[:i]
        for size in (1, 2, 3):  # 「On ... wrote:」可能被折成几行
            block = lines[i:i + size]
            if not all(block):  # 不跨空行
                break
            if _ATTRIBUTION.fullmatch(" ".join(block)) or (
                    size == 1 and _ATTRIBUTION_ZH.fullmatch(line)):
                rest = lines[i + size:]
                first = next((x for x in rest if x), "")
                # 引用有 > 记号就只去掉那些行，下面可能还有回复；没有记号就整段去掉
                return lines[:i] + (_cut_quotes(rest, forwarded) if first.startswith(">") else [])
    return lines


def _cut_signature(lines: list[str]) -> list[str]:
    for i, line in enumerate(lines):
        rest = [x for x in lines[i + 1:] if x]
        if (line == "--" and len(rest) <= MAX_SIGNATURE_LINES
                and sum(map(len, rest)) <= MAX_SIGNATURE_CHARS):
            return lines[:i]
    return lines


def _join(lines: list[str]) -> str:
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def clean(body: str, subject: str = "") -> str:
    text = _URL.sub(r"\1", _INVISIBLE.sub("", body))
    lines = [" ".join(line.split()) for line in text.splitlines()]
    kept = _cut_quotes(lines, bool(_FORWARD.match(subject)))
    kept = [x for x in kept if not x.startswith(">")]
    kept = [x for x in _cut_signature(kept) if not _MOBILE.match(x)]
    return _join(kept) or _join(lines)  # 全被清掉就留原文


def fill(conn: psycopg.Connection) -> int:
    """清理还没清理过的信。"""
    rows = conn.execute(
        "SELECT gmail_id, body_text, subject FROM emails WHERE body_clean IS NULL").fetchall()
    with conn.transaction(), conn.cursor() as cur:
        cur.executemany("UPDATE emails SET body_clean = %s WHERE gmail_id = %s",
                        [(clean(body, subject), gmail_id) for gmail_id, body, subject in rows])
    return len(rows)
