import datetime as dt
from collections import Counter
from collections.abc import Iterable

import psycopg

from mailpilot import clean
from mailpilot.gmail import Gmail, GmailError, NotFound
from mailpilot.log import log
from mailpilot.parse import parse
from mailpilot.sensitive import is_sensitive

EXCLUDED_LABELS = {"SPAM", "TRASH", "DRAFT"}
MAX_CONSECUTIVE_API_FAILURES = 3
MAX_ATTEMPTS = 5  # 信本身有问题时，最多试几次；API 失败不算


class SyncError(RuntimeError):
    """讯息可以直接给使用者看。"""


def start_date(now: dt.datetime, years: int) -> dt.datetime:
    """第一次同步那天的 0 点，往前 N 年。"""
    day = now.replace(hour=0, minute=0, second=0, microsecond=0)
    try:
        return day.replace(year=day.year - years)
    except ValueError:  # 2 月 29 日
        return day.replace(year=day.year - years, day=28)


def _store(conn: psycopg.Connection, row: dict) -> None:
    columns = ", ".join(row)
    values = ", ".join(f"%({c})s" for c in row)
    conn.execute(
        f"INSERT INTO emails ({columns}) VALUES ({values}) ON CONFLICT (gmail_id) DO NOTHING",
        row,
    )


def _delete(conn: psycopg.Connection, gmail_id: str) -> str:
    deleted = conn.execute("DELETE FROM emails WHERE gmail_id = %s", [gmail_id]).rowcount
    return "deleted" if deleted else "skipped"


def _align(conn: psycopg.Connection, gmail: Gmail, gmail_id: str, stored: bool,
           start: dt.datetime) -> str:
    """让本地这封信和 Gmail 现在的状态一致。重复执行结果一样。"""
    try:
        if stored:
            message = None
            labels = gmail.message_labels(gmail_id)
        else:
            message = gmail.message(gmail_id)
            labels = message.get("labelIds", [])
    except NotFound:
        return _delete(conn, gmail_id)
    if EXCLUDED_LABELS & set(labels):
        return _delete(conn, gmail_id)
    if message is None:
        changed = conn.execute(
            """UPDATE emails SET labels = %(labels)s, is_read = %(read)s, is_sent = %(sent)s
               WHERE gmail_id = %(id)s AND labels IS DISTINCT FROM %(labels)s""",
            {"labels": labels, "read": "UNREAD" not in labels, "sent": "SENT" in labels,
             "id": gmail_id},
        ).rowcount
        return "updated" if changed else "unchanged"
    row = parse(message)
    if row["date"] < start:
        return "skipped"
    _store(conn, row)
    return "saved"


def _record_failure(conn: psycopg.Connection, gmail_id: str, error: Exception) -> None:
    log.warning("failed id=%s error=%s", gmail_id, type(error).__name__)
    conn.execute(
        """INSERT INTO sync_failures (gmail_id, error_type) VALUES (%s, %s)
           ON CONFLICT (gmail_id) DO UPDATE SET error_type = excluded.error_type,
               attempts = sync_failures.attempts + 1, last_failed_at = now()""",
        [gmail_id, type(error).__name__],
    )


def _stored_labels(conn: psycopg.Connection) -> dict[str, set[str]]:
    return {r[0]: set(r[1]) for r in conn.execute("SELECT gmail_id, labels FROM emails")}


def _align_all(conn: psycopg.Connection, gmail: Gmail, ids: Iterable[str], stored: dict[str, set[str]],
               start: dt.datetime, progress) -> Counter:
    """逐封处理。单封失败就记录并跳过；API 连续失败 3 次才停。"""
    ids = list(ids)
    result: Counter = Counter()
    api_failures = 0
    for n, gmail_id in enumerate(ids, 1):
        try:
            with conn.transaction():
                outcome = _align(conn, gmail, gmail_id, gmail_id in stored, start)
                conn.execute("DELETE FROM sync_failures WHERE gmail_id = %s", [gmail_id])
            result[outcome] += 1
            api_failures = 0
        except GmailError as e:
            _record_failure(conn, gmail_id, e)
            result["failed"] += 1
            api_failures += 1
            if api_failures == MAX_CONSECUTIVE_API_FAILURES:
                raise SyncError(f"{e}。连续 {api_failures} 次失败，已停止；再执行一次会接着跑") from e
        except (psycopg.DataError, ValueError, KeyError, TypeError, AssertionError,
                RecursionError) as e:
            _record_failure(conn, gmail_id, e)
            result["failed"] += 1
        progress(n, len(ids))
    return result


def _finish(conn: psycopg.Connection, history_id: str) -> None:
    """全部处理完才前进。中途当掉的话，下次从旧的 historyId 重做。"""
    conn.execute("UPDATE sync_state SET last_history_id = %s, last_sync_at = now()", [history_id])


def _first(conn: psycopg.Connection, gmail: Gmail, years: int, progress) -> Counter:
    state = conn.execute("SELECT sync_start_date, last_history_id FROM sync_state").fetchone()
    if not state:
        # 先记 historyId 再拉信：同步途中的变化，之后由增量同步补上。
        state = conn.execute(
            """INSERT INTO sync_state (sync_start_date, last_history_id) VALUES (%s, %s)
               RETURNING sync_start_date, last_history_id""",
            [start_date(dt.datetime.now().astimezone(), years), gmail.profile()["historyId"]],
        ).fetchone()
    start, history_id = state
    stored = _stored_labels(conn)
    listed = dict.fromkeys(gmail.list_ids(int(start.timestamp())))
    result = _align_all(conn, gmail, [i for i in listed if i not in stored], stored, start, progress)
    _finish(conn, history_id)
    return result


def _changed_ids(gmail: Gmail, since: str, stored: dict[str, set[str]]) -> tuple[dict[str, None], str]:
    """有变化的信，和新的 historyId。本地没有的信，只管新来的和从 Spam/Trash 移回来的。"""
    ids: dict[str, None] = {}
    latest = None
    for page in gmail.history(since):
        latest = latest or page["historyId"]  # 用第一页的：翻页途中的变化下次会再看到
        for record in page.get("history", []):
            for kind in ("messagesAdded", "messagesDeleted", "labelsAdded", "labelsRemoved"):
                for change in record.get(kind, []):
                    gmail_id = change["message"]["id"]
                    if gmail_id in stored and kind.startswith("labels"):
                        # 加的本机都有、移除的本机都没有：已经一致（多半是自己加的 label），不用再查
                        touched, mine = set(change["labelIds"]), stored[gmail_id]
                        if touched <= mine if kind == "labelsAdded" else not touched & mine:
                            continue
                    restored = kind == "labelsRemoved" and EXCLUDED_LABELS & set(change["labelIds"])
                    if gmail_id in stored or kind == "messagesAdded" or restored:
                        ids[gmail_id] = None
    return ids, latest or since


def _incremental(conn: psycopg.Connection, gmail: Gmail, progress) -> Counter:
    start, since = conn.execute("SELECT sync_start_date, last_history_id FROM sync_state").fetchone()
    stored = _stored_labels(conn)
    retry = [r[0] for r in conn.execute(
        "SELECT gmail_id FROM sync_failures WHERE attempts < %s OR error_type = 'GmailError'",
        [MAX_ATTEMPTS])]
    try:
        ids, latest = _changed_ids(gmail, since, stored)
    except NotFound:
        # historyId 过期：整个范围重新对齐。本地每封都向 Gmail 确认，不会只凭清单就删。
        log.warning("history expired, realigning")
        latest = gmail.profile()["historyId"]
        ids = dict.fromkeys(gmail.list_ids(int(start.timestamp()))) | dict.fromkeys(stored)
    result = _align_all(conn, gmail, ids | dict.fromkeys(retry), stored, start, progress)
    _finish(conn, latest)
    return result


def _recheck_sensitive(conn: psycopg.Connection) -> int:
    """规则改过之后，旧信的标记也跟着更新。"""
    changes = [
        (new, gmail_id)
        for gmail_id, subject, sender, old in conn.execute(
            "SELECT gmail_id, subject, sender, is_sensitive FROM emails")
        if (new := is_sensitive(subject, sender)) != old
    ]
    with conn.cursor() as cur:
        cur.executemany("UPDATE emails SET is_sensitive = %s WHERE gmail_id = %s", changes)
    return len(changes)


def sync(conn: psycopg.Connection, gmail: Gmail, years: int, progress=lambda *_: None) -> Counter:
    """没做完首次同步就先做完，然后做增量同步。可以随时中断重跑。conn 必须是 autocommit。"""
    if not conn.execute("SELECT pg_try_advisory_lock(711)").fetchone()[0]:
        raise SyncError("另一个同步正在执行")
    try:
        result: Counter = Counter()
        if not conn.execute("SELECT 1 FROM sync_state WHERE last_sync_at IS NOT NULL").fetchone():
            result += _first(conn, gmail, years, progress)
        result += _incremental(conn, gmail, progress)
        rechecked = _recheck_sensitive(conn)
        clean.fill(conn)
        log.info("sync done %s sensitive_changed=%d", dict(result), rechecked)
        return result
    except Exception as e:
        log.error("sync stopped error=%s", type(e).__name__)
        raise
    finally:
        if not conn.closed and not conn.broken:
            conn.execute("SELECT pg_advisory_unlock(711)")


def compare(conn: psycopg.Connection, gmail: Gmail) -> dict[str, int]:
    """验收用：拿 Gmail 现在的清单和本地比对，只比 ID，不改任何东西。"""
    state = conn.execute("SELECT sync_start_date FROM sync_state").fetchone()
    if not state:
        raise SyncError("还没同步过，请先执行 sync")
    listed = set(gmail.list_ids(int(state[0].timestamp())))
    stored = set(_stored_labels(conn))
    return {"gmail": len(listed), "stored": len(stored),
            "missing": len(listed - stored), "extra": len(stored - listed)}
