"""给 Gmail 的信加 AI/ label，并从使用者的修改中学习。

action_log 每封信的最后一笔 = 我们最后看到的 AI/ label。和现在不同，就是使用者改的。
"""
from collections import Counter
from email.utils import parseaddr

import psycopg
import requests

from mailpilot import classify, llm
from mailpilot.gmail import Gmail, GmailError, NotFound
from mailpilot.log import log
from mailpilot.sync import MAX_CONSECUTIVE_API_FAILURES, SyncError

FIRST_BATCH = 10  # 启用时，从最近第几封收到的信开始算「新信」
REMOVED = "其他"  # 只拿掉 label、没换新的

_LAST = """LEFT JOIN LATERAL (SELECT action, labels FROM action_log a
           WHERE a.gmail_id = e.gmail_id ORDER BY id DESC LIMIT 1) last ON true"""


def _record(conn: psycopg.Connection, gmail_id: str, action: str, labels: list[str]) -> None:
    conn.execute("INSERT INTO action_log (gmail_id, action, labels) VALUES (%s, %s, %s)",
                 [gmail_id, action, labels])


def check_labels_exist(conn: psycopg.Connection, names: dict[str, str]) -> None:
    """用过的 label 在 Gmail 被删或改名时停下来，不然会误以为每封信都被使用者拿掉了。"""
    used = {r[0] for r in conn.execute("SELECT DISTINCT unnest(labels) FROM action_log")}
    if missing := used - set(names.values()):
        raise SyncError("Gmail 里找不到这些 label，可能被删除或改名：" + "、".join(f"AI/{m}" for m in sorted(missing))
                        + "。为免误判，已停止，没有改动任何信")


def _learn(conn: psycopg.Connection, thread_id: str, gmail_id: str, sender: str, label: str) -> bool:
    """陌生寄件人：记住他。混合：当作训练例子。使用者亲自选了类别的寄件人：不变。"""
    address = parseaddr(sender)[1].lower()
    if not address:
        return False
    row = conn.execute("SELECT label, learned FROM sender_labels WHERE address = %s", [address]).fetchone()
    if row is None:
        conn.execute(
            """INSERT INTO sender_labels (address, position, label, labeled_at, learned)
               SELECT %s, coalesce(max(position), -1) + 1, %s, now(), true FROM sender_labels""", [address, label])
    elif row[1]:
        conn.execute("UPDATE sender_labels SET label = %s, labeled_at = now() WHERE address = %s", [label, address])
    elif row[0] == classify.MIXED:
        conn.execute(
            """INSERT INTO labeled_threads (thread_id, gmail_id, split, position, label, labeled_at)
               SELECT %s, %s, 'train', coalesce(max(position), -1) + 1, %s, now() FROM labeled_threads
               ON CONFLICT (thread_id) DO UPDATE SET gmail_id = EXCLUDED.gmail_id,
                   label = EXCLUDED.label, labeled_at = EXCLUDED.labeled_at""", [thread_id, gmail_id, label])
    else:
        return False
    return True


def read_changes(conn: psycopg.Connection, names: dict[str, str], order: list[str]) -> Counter:
    """找出使用者改过的 label。同一个 thread 以最新一封有改动的信为准。names：label ID → 类别。"""
    result: Counter = Counter()
    handled = set()
    with conn.transaction():
        rows = conn.execute(
            f"""SELECT e.gmail_id, e.thread_id, e.sender, e.labels, last.action, last.labels, c.label
                FROM emails e {_LAST} LEFT JOIN classifications c USING (thread_id)
                WHERE NOT e.is_sent AND (last.action IS NOT NULL OR e.labels && %s)
                ORDER BY e.date DESC, e.gmail_id""", [list(names)]).fetchall()
        for gmail_id, thread_id, sender, labels, action, before, current in rows:
            now = {names[i] for i in labels if i in names}
            if now == set(before or []):
                continue
            if action in (None, "undo") and now == {current}:
                _record(conn, gmail_id, "label", [current])  # 上次贴完、还没记录就中断了
                continue
            _record(conn, gmail_id, "user", sorted(now))
            if thread_id in handled:
                continue
            handled.add(thread_id)
            choices = (now - set(before or [])) or now
            label = min(choices, key=order.index) if choices else None
            conn.execute(
                """INSERT INTO classifications (thread_id, label, user_corrected, stopped)
                   VALUES (%s, %s, true, %s) ON CONFLICT (thread_id) DO UPDATE SET
                   label = EXCLUDED.label, user_corrected = true, stopped = EXCLUDED.stopped""",
                [thread_id, label or REMOVED, label is None])
            if label is None:
                result["removed"] += 1
            else:
                result["corrected"] += 1
                result["learned"] += _learn(conn, thread_id, gmail_id, sender, label)
    return result


def classify_new(conn: psycopg.Connection, embedder=None, progress=lambda n, total: None) -> int:
    """还没分类的 thread 各分一次，只存数据库。每次重新训练，所以新的更正会马上用到。"""
    waiting = conn.execute(
        """SELECT DISTINCT ON (thread_id) thread_id, gmail_id, sender FROM emails e
           WHERE NOT is_sent AND NOT EXISTS (SELECT 1 FROM classifications c WHERE c.thread_id = e.thread_id)
           ORDER BY thread_id, date DESC, gmail_id""").fetchall()
    if not waiting:
        return 0
    classify.fill_vectors(conn, embedder, progress)
    known, senders = classify.vectors(conn), classify.sender_list(conn)
    model = classify.train(conn, known)
    decided = [(t, *classify.decide(senders, model, sender, known[g])) for t, g, sender in waiting]
    with conn.transaction(), conn.cursor() as cur:
        cur.executemany(
            """INSERT INTO classifications (thread_id, predicted_label, label, confidence)
               VALUES (%s, %s, %s, %s)""", [(t, label, label, confidence) for t, label, confidence in decided])
    return len(decided)


def classify_with_llm(conn: psycopg.Connection, categories: dict[str, str], examples: dict[str, list[str]],
                      since=None, limit: int | None = None, progress=lambda n, total: None) -> Counter:
    """手动标记还不够时用。一封约 2 秒，所以只分要加 label 的对话，不分全部旧信；分好一封存一封，中断后可以接着跑。
    敏感信不给模型看，就不分。寄件人已经有答案的（从更正学到的）不用问模型。"""
    rows = conn.execute(
        """SELECT * FROM (SELECT DISTINCT ON (thread_id) thread_id, gmail_id, sender, subject, body_clean, is_sensitive, date
                          FROM emails e WHERE NOT is_sent
                            AND NOT EXISTS (SELECT 1 FROM classifications c WHERE c.thread_id = e.thread_id)
                          ORDER BY thread_id, date DESC, gmail_id) newest
           WHERE %(since)s::timestamptz IS NULL OR date >= %(since)s ORDER BY date DESC, gmail_id LIMIT %(limit)s""",
        {"since": since, "limit": limit}).fetchall()
    senders, result, in_a_row = classify.sender_list(conn), Counter(), 0
    for n, (thread_id, gmail_id, sender, subject, body, sensitive, _) in enumerate(rows, 1):
        label = senders.get(parseaddr(sender)[1].lower(), classify.MIXED)
        if label == classify.MIXED and sensitive:
            result["sensitive"] += 1
            continue
        if label == classify.MIXED:
            try:
                label = classify.ask_llm(conn, categories, examples, sender, subject, body or "")
            except requests.RequestException as e:
                raise SyncError(f"分类停了。{llm.advice()}。已经分好的有存，再执行一次会接着跑") from e
            except (ValueError, KeyError, TypeError) as e:  # 这封下次再试
                log.warning("label failed id=%s error=%s", gmail_id, type(e).__name__)
                result["failed"] += 1
                in_a_row += 1
                if in_a_row == MAX_CONSECUTIVE_API_FAILURES:
                    raise SyncError(f"笔电的模型连续 {in_a_row} 次回传坏的答案，已停止；再执行一次会接着跑") from e
                continue
            in_a_row = 0
        conn.execute("INSERT INTO classifications (thread_id, predicted_label, label) VALUES (%s, %s, %s)", [thread_id, label, label])
        result["done"] += 1
        progress(n, len(rows))
    return result


def start_time(conn: psycopg.Connection, save: bool):
    """「新信」从哪时候开始算。第一次启用时，定在最近第 10 封收到的信。"""
    since = conn.execute("SELECT labeling_since FROM sync_state").fetchone()[0]
    if since is None:
        since = conn.execute(
            """SELECT min(date) FROM (SELECT date FROM emails WHERE NOT is_sent
               ORDER BY date DESC LIMIT %s) newest""", [FIRST_BATCH]).fetchone()[0]
        if save:
            conn.execute("UPDATE sync_state SET labeling_since = %s", [since])
    return since


def waiting(conn: psycopg.Connection, names: dict[str, str], since=None, limit: int | None = None) -> list[tuple]:
    """要加 label 的 (gmail_id, 类别)。since 是 None 代表旧信：每个 thread 只加最新一封收到的。"""
    which = ("e.date >= %(since)s" if since else
             """e.gmail_id = (SELECT gmail_id FROM emails n WHERE n.thread_id = e.thread_id AND NOT n.is_sent
                              ORDER BY date DESC, gmail_id LIMIT 1)""")
    return conn.execute(
        f"""SELECT e.gmail_id, c.label FROM emails e JOIN classifications c USING (thread_id) {_LAST}
            WHERE NOT e.is_sent AND NOT c.stopped AND (last.action IS NULL OR last.action = 'undo')
              AND NOT e.labels && %(ids)s AND {which}
            ORDER BY e.date DESC, e.gmail_id LIMIT %(limit)s""",
        {"since": since, "ids": list(names), "limit": limit}).fetchall()


def _change(conn: psycopg.Connection, gmail: Gmail, todo: list[tuple], action: str, progress) -> Counter:
    """todo：(gmail_id, 要加的 ID, 要拿掉的 ID, 之后的类别)。单封失败就跳过，连续失败才停。"""
    result: Counter = Counter()
    failures = 0
    for n, (gmail_id, add, remove, after) in enumerate(todo, 1):
        try:
            labels = gmail.change_our_labels(gmail_id, add=add, remove=remove)
        except NotFound:
            result["gone"] += 1  # 信已经删掉，下次同步会处理
        except GmailError as e:
            log.warning("%s failed id=%s status=%s", action, gmail_id, e.status)
            result["failed"] += 1
            failures += 1
            if failures == MAX_CONSECUTIVE_API_FAILURES:
                raise SyncError(f"{e}。连续 {failures} 次失败，已停止；再执行一次会接着跑") from e
        else:
            failures = 0
            with conn.transaction():  # 一起更新，不然下次会误以为是使用者改的
                conn.execute("UPDATE emails SET labels = %s WHERE gmail_id = %s", [labels, gmail_id])
                _record(conn, gmail_id, action, after)
            result["done"] += 1
        progress(n, len(todo))
    log.info("%s %s", action, dict(result))
    return result


def add_labels(conn: psycopg.Connection, gmail: Gmail, todo: list[tuple], names: dict[str, str],
               progress=lambda n, total: None) -> Counter:
    ids = {category: i for i, category in names.items()}
    return _change(conn, gmail, [(g, [ids[c]], [], [c]) for g, c in todo], "label", progress)


def undo(conn: psycopg.Connection, gmail: Gmail, names: dict[str, str],
         progress=lambda n, total: None) -> Counter:
    """拿掉系统加的 label；使用者自己改过的不动。之后要重新启用才会再加。"""
    ids = {category: i for i, category in names.items()}
    todo = [(g, [], [ids[c] for c in labels if c in ids], []) for g, labels in conn.execute(
        f"SELECT e.gmail_id, last.labels FROM emails e {_LAST} WHERE last.action = 'label'")]
    conn.execute("UPDATE sync_state SET labeling_since = NULL")
    return _change(conn, gmail, todo, "undo", progress)
