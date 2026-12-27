"""唯一可以呼叫 Gmail API 的模块。只能读取，和加/移除 AI/ label。

gmail.modify 权限本身允许寄信和移到垃圾桶，所以这里只放行两种 POST，其他一律拒绝。

错误讯息只含状态码和原因代码，不含邮件内容。
"""
import random
import re
import time
from collections.abc import Iterator

import requests
from google.auth.exceptions import RefreshError, TransportError
from google.auth.transport.requests import AuthorizedSession

from mailpilot import auth

BASE = "https://gmail.googleapis.com/gmail/v1/users/me/"
UNITS_PER_SECOND = 90  # 官方上限 6,000 units/分钟（每秒 100），留一点余地
MAX_ATTEMPTS = 7  # 等 1+2+4+8+16+32 秒，足够跨过每分钟额度
PREFIX = "AI/"
_ALLOWED_POST = re.compile(r"labels|messages/[A-Za-z0-9_-]+/modify")
RATE_LIMIT_REASONS = {"rateLimitExceeded", "userRateLimitExceeded"}


class GmailError(RuntimeError):
    def __init__(self, status: int | None, reason: str):
        super().__init__(f"Gmail API 失败（{status or '无回应'}，{reason}）")
        self.status = status
        self.reason = reason


class NotFound(GmailError):
    """信已不存在，或 historyId 已过期。"""


def _reason(response: requests.Response) -> str:
    try:
        return response.json()["error"]["errors"][0]["reason"]
    except (ValueError, KeyError, IndexError, TypeError):
        return "unknown"


class Gmail:
    def __init__(self, session=None):
        self._session = session or AuthorizedSession(auth.load())
        self._next_slot = 0.0
        self._ours: dict[str, str] = {}

    def _get(self, path: str, units: int, **params) -> dict:
        return self._call(path, units, params, None)

    def _post(self, path: str, units: int, body: dict) -> dict:
        if not _ALLOWED_POST.fullmatch(path):
            raise ValueError("不允许的 Gmail 动作")
        return self._call(path, units, None, body)

    def _call(self, path: str, units: int, params: dict | None, body: dict | None) -> dict:
        status, reason = None, "unknown"
        for attempt in range(MAX_ATTEMPTS):
            if attempt:
                time.sleep(2 ** (attempt - 1) + random.random())
            now = time.monotonic()
            time.sleep(max(0.0, self._next_slot - now))
            self._next_slot = max(now, self._next_slot) + units / UNITS_PER_SECOND
            try:
                if body is None:
                    r = self._session.get(BASE + path, params=params, timeout=30)
                else:
                    r = self._session.post(BASE + path, json=body, timeout=30)
            except RefreshError as e:
                if not e.retryable:
                    raise auth.AuthError(
                        "OAuth 授权已失效，请重新授权：uv run python -m mailpilot auth"
                    ) from e
                status, reason = None, type(e).__name__
                continue
            except (requests.RequestException, TransportError) as e:
                status, reason = None, type(e).__name__
                continue
            if r.status_code == 200:
                return r.json()
            status, reason = r.status_code, _reason(r)
            if reason == "insufficientPermissions":
                raise auth.AuthError("目前的授权只能读取，请重新授权：uv run python -m mailpilot auth")
            if status == 404:
                raise NotFound(status, reason)
            if not (status == 429 or status >= 500 or reason in RATE_LIMIT_REASONS):
                break
        raise GmailError(status, reason)

    def _pages(self, path: str, units: int, **params) -> Iterator[dict]:
        while True:
            page = self._get(path, units, **params)
            yield page
            if not page.get("nextPageToken"):
                return
            params["pageToken"] = page["nextPageToken"]

    def profile(self) -> dict:
        return self._get("profile", 1)

    def list_ids(self, after_epoch: int, attachments: bool = False) -> Iterator[str]:
        """某时间点之后的信件 ID。API 预设不含 Spam 和 Trash。attachments：只要有附件的。"""
        query = f"after:{after_epoch} -in:drafts" + (" {has:attachment filename:pdf}" if attachments else "")
        for page in self._pages("messages", 5, q=query, maxResults=500):
            for message in page.get("messages", []):
                yield message["id"]

    def message(self, gmail_id: str) -> dict:
        return self._get(f"messages/{gmail_id}", 60, format="full")

    def attachment(self, gmail_id: str, attachment_id: str) -> str:
        """附件内容（base64url）。只读。"""
        return self._get(f"messages/{gmail_id}/attachments/{attachment_id}", 60).get("data", "")

    def message_labels(self, gmail_id: str) -> list[str]:
        return self._get(f"messages/{gmail_id}", 20, format="minimal").get("labelIds", [])

    def history(self, start_history_id: str) -> Iterator[dict]:
        """每页含 history 和最新 historyId。过期时 raise NotFound，要重新对齐。"""
        yield from self._pages("history", 2, startHistoryId=start_history_id, maxResults=500)

    def our_labels(self) -> dict[str, str]:
        """label ID → 类别，只含 AI/ 开头的。"""
        labels = self._get("labels", 1).get("labels", [])
        self._ours = {x["id"]: x["name"][len(PREFIX):] for x in labels
                    if x.get("type") == "user" and x["name"].startswith(PREFIX)}
        return dict(self._ours)

    def create_our_label(self, category: str) -> None:
        self._post("labels", 5, {"name": PREFIX + category})

    def change_our_labels(self, gmail_id: str, add: list[str] = (), remove: list[str] = ()) -> list[str]:
        """只接受 our_labels() 看过的 ID，所以碰不到 INBOX、TRASH 或使用者自己的 label。回传改后的 label。"""
        if not {*add, *remove} <= self._ours.keys():
            raise ValueError("只能加或移除 AI/ label")
        return self._post(f"messages/{gmail_id}/modify", 5,
                          {"addLabelIds": list(add), "removeLabelIds": list(remove)}).get("labelIds", [])
