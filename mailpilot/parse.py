"""把 Gmail 的 message JSON 转成 emails 的一行。"""
import base64
import datetime as dt
import re
from email.errors import HeaderParseError
from email.header import decode_header, make_header
from email.message import Message
from html.parser import HTMLParser

from mailpilot.sensitive import is_sensitive

BLOCK_TAGS = {
    "address", "article", "blockquote", "br", "div", "footer", "h1", "h2", "h3", "h4",
    "h5", "h6", "header", "hr", "li", "ol", "p", "section", "table", "td", "th", "tr", "ul",
}


class _Text(HTMLParser):
    def __init__(self):
        super().__init__()
        self.out: list[str] = []
        self.hidden: str | None = None

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "title"):
            self.hidden = tag
        elif tag in BLOCK_TAGS:
            self.out.append("\n")

    def handle_endtag(self, tag):
        if tag == self.hidden:
            self.hidden = None
        elif tag in BLOCK_TAGS:
            self.out.append("\n")

    def handle_data(self, data):
        if not self.hidden:
            self.out.append(re.sub(r"\s+", " ", data))


def html_to_text(html: str) -> str:
    parser = _Text()
    parser.feed(html)
    parser.close()
    lines = (" ".join(line.split()) for line in "".join(parser.out).split("\n"))
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def _clean(text: str) -> str:
    """去掉 Postgres 存不了的字元（NUL、落单的 surrogate）。"""
    return text.replace("\x00", "").encode("utf-8", "replace").decode("utf-8")


def _headers(part: dict) -> dict[str, list[str]]:
    result: dict[str, list[str]] = {}
    for h in part.get("headers", []):
        result.setdefault(h["name"].lower(), []).append(h["value"])
    return result


def _header(headers: dict, name: str) -> str | None:
    if name not in headers:
        return None
    value = ", ".join(headers[name])
    if "=?" in value:
        try:
            value = str(make_header(decode_header(value)))
        except (HeaderParseError, LookupError, UnicodeError, ValueError):
            pass
    return _clean(value)


def _decode(part: dict) -> str:
    data = part.get("body", {}).get("data", "")
    raw = base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))
    message = Message()
    message["Content-Type"] = (_headers(part).get("content-type") or ["text/plain"])[0]
    # Gmail 通常已转成 UTF-8，但 header 仍写原本的 charset，所以先试 UTF-8。
    for charset in ("utf-8", message.get_content_charset()):
        try:
            return raw.decode(charset or "utf-8")
        except (UnicodeDecodeError, LookupError):
            pass
    return raw.decode("utf-8", "replace")


def _body(part: dict) -> str:
    if part.get("filename"):  # 附件
        return ""
    mime = part.get("mimeType", "").lower()
    if mime == "text/plain":
        return _decode(part).strip()
    if mime == "text/html":
        return html_to_text(_decode(part))
    children = part.get("parts", [])
    if mime == "multipart/alternative":  # 同一内容的不同版本：先用纯文字
        children = sorted(children, key=lambda p: p.get("mimeType") != "text/plain")
        return next((text for text in map(_body, children) if text), "")
    return "\n\n".join(text for text in map(_body, children) if text)


def parse(message: dict) -> dict:
    payload = message["payload"]
    h = _headers(payload)
    labels = message.get("labelIds", [])
    sender = _header(h, "from") or ""
    subject = _header(h, "subject") or ""
    recipients = [_header(h, n) for n in ("to", "cc", "bcc")]
    return {
        "gmail_id": message["id"],
        "thread_id": message["threadId"],
        "sender": sender,
        "recipients": ", ".join(r for r in recipients if r),
        "subject": subject,
        "date": dt.datetime.fromtimestamp(int(message["internalDate"]) / 1000, dt.timezone.utc),
        "body_text": _clean(_body(payload)),
        "labels": labels,
        "is_read": "UNREAD" not in labels,
        "is_sent": "SENT" in labels,
        "is_sensitive": is_sensitive(subject, sender),
        "auto_submitted": _header(h, "auto-submitted"),
        "precedence": _header(h, "precedence"),
        "in_reply_to": _header(h, "in-reply-to"),
        "references_header": _header(h, "references"),
        "list_unsubscribe": _header(h, "list-unsubscribe"),
    }
