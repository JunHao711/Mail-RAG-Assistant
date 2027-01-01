"""手动标记：抽 250 个 thread，在终端逐个标，结束时自动加密备份。"""
import datetime as dt
import json
import random
import re
import unicodedata
from collections import Counter
from email.utils import parseaddr
from pathlib import Path

import psycopg
from cryptography.fernet import InvalidToken

from mailpilot import auth, classify, clean

TEST_SIZE, TRAIN_SIZE = 50, 200
MERGED = {"广告": "推广", "newsletter": "推广", "社交": "推广"}  # 2026-12-21 合并的旧类别
MAX_PER_SENDER = 3  # 训练资料里同一寄件人最多几个，避免都是同一种信
BACKUP_DIR = Path.home() / "mail-pilot-backups"

# 只用来让少见的类别多抽一些；不是答案，标记时也不显示。
_HINTS = {name: re.compile(pattern) for name, pattern in {
    "求职": r"your application|application (was|has|for|to|received|status|update|submitted|viewed)"
            r"|applied|interview|temu ?duga|thank you for applying|offer letter|面试|應徵",
    "账单": r"invoice|\bbills?\b|\bbil\b|statement|payment|penyata|bayaran|receipt|resit"
            r"|transaction|refund|insurance|takaful|账单|帳單|发票|收据|付款|保险|保單",
    "学校": r"universit|college|school|student|semester|assignment|exam|\.edu\b|kolej|pelajar"
            r"|学校|大学|课程|考试|学生",
    "订单": r"\border\b|shipped|shipment|deliver|parcel|tracking|pesanan|penghantaran|flight"
            r"|booking|reservation|订单|发货|快递|包裹|物流",
    "通知": r"security|sign[- ]?in|log ?in|password|verif|new device|github|akaun|验证|密码|登录",
    "职位推荐": r"\bjobs?\b|hiring|vacanc|career|jobstreet|indeed|glints|jawatan|招聘|职位",
    "社交": r"facebook|instagram|linkedin|twitter|tiktok|reddit|discord|quora|youtube|pinterest",
    "newsletter": r"newsletter|digest|weekly|daily|monthly|周报|日报",
    "广告": r"\bsale\b|% ?off|discount|voucher|promo|deal|offer|jualan|diskaun|优惠|折扣|促销",
}.items()}
# 补标用，比上面严格，只看标题。(数量, 同一寄件人最多几个, 条件)
_EXTRA = {
    "求职": (25, 4, re.compile(
        r"your application|you applied|application (was|has|received|status|update|submitted|viewed)"
        r"|interview|temu ?duga|thank you for applying|offer letter|面试")),
    "订单": (20, 3, re.compile(
        r"\border (#|no|number|confirm|has|is|update|placed|received|summary)|your order|shipped"
        r"|out for delivery|delivered|parcel|tracking (no|number)|e-?ticket|itinerary"
        r"|booking (confirm|ref|id|no)|pesanan anda|订单|发货|快递|包裹")),
    "个人": (15, 2, None),  # 不像自动寄出，而且寄件人很少来信
}
MAX_THREADS_OF_A_PERSON = 5
# 最后一批由目前的分类器挑：最像这几类的，加上最没把握的（None）。只决定标哪些，不给答案。
_LAST = {"求职": 20, "个人": 15, "账单": 10, None: 15}
MAX_LAST_PER_SENDER = 3
NEW_TEST_SIZE = 100
TOP_SENDERS, SUBJECTS_SHOWN = 100, 10
MIXED = classify.MIXED
_AUTOMATED = re.compile(r"no-?reply|do-?not-?reply|notif|support|info@|news|mail|alert|team|hello@")


class LabelError(RuntimeError):
    """讯息可以直接给使用者看。"""


def _hint(sender: str, subject: str, bulk: bool, replied: bool) -> str:
    if replied or not (bulk or _AUTOMATED.search(parseaddr(sender)[1].lower())):
        return "个人"
    text = f"{sender} {subject}".casefold()
    return next((name for name, pattern in _HINTS.items() if pattern.search(text)), "没有线索")


def _received_threads(conn: psycopg.Connection) -> list[tuple]:
    """每个 thread 最新一封收到的信：(thread_id, gmail_id, 寄件人, 标题, 群发, 我回过)"""
    return conn.execute(
        """SELECT DISTINCT ON (thread_id) thread_id, gmail_id, sender, subject,
                  list_unsubscribe IS NOT NULL,
                  EXISTS (SELECT 1 FROM emails s WHERE s.thread_id = e.thread_id AND s.is_sent)
           FROM emails e WHERE NOT is_sent ORDER BY thread_id, date DESC, gmail_id""").fetchall()


def _insert(conn: psycopg.Connection, chosen: list[tuple], first_position: int) -> None:
    with conn.transaction(), conn.cursor() as cur:
        cur.executemany(
            "INSERT INTO labeled_threads (thread_id, gmail_id, split, position) VALUES (%s, %s, %s, %s)",
            [(t[0], t[1], split, i) for i, (t, split) in enumerate(chosen, first_position)])


def create_extra(conn: psycopg.Connection, rng: random.Random | None = None) -> int:
    """第一批标完后，补抽少见的类别。只加进训练，只抽一次。"""
    done = {r[0]: r[1] for r in conn.execute("SELECT thread_id, split FROM labeled_threads")}
    unlabeled = conn.execute("SELECT 1 FROM labeled_threads WHERE label IS NULL LIMIT 1").fetchone()
    if unlabeled or len(done) != TEST_SIZE + TRAIN_SIZE:
        return 0
    rng = rng or random.Random()
    threads = _received_threads(conn)
    volume = Counter(parseaddr(t[2])[1].lower() for t in threads)
    pool = [t for t in threads if t[0] not in done]
    rng.shuffle(pool)
    chosen: dict[str, tuple] = {}
    for size, per_sender, pattern in _EXTRA.values():
        senders, picked = Counter(), 0
        for t in pool:
            address = parseaddr(t[2])[1].lower()
            match = (pattern.search(t[3].casefold()) if pattern else
                     _hint(*t[2:]) == "个人" and volume[address] <= MAX_THREADS_OF_A_PERSON)
            if picked < size and match and t[0] not in chosen and senders[address] < per_sender:
                senders[address] += 1
                picked += 1
                chosen[t[0]] = t
    extra = [(t, "train") for t in chosen.values()]
    rng.shuffle(extra)
    _insert(conn, extra, len(done))
    return len(extra)


def create_last(conn: psycopg.Connection) -> int:
    """前两批都标完后，用分类器挑最后一批。只加进训练，只抽一次。"""
    done = {r[0] for r in conn.execute("SELECT thread_id FROM labeled_threads")}
    unlabeled = conn.execute("SELECT 1 FROM labeled_threads WHERE label IS NULL LIMIT 1").fetchone()
    first_two = TEST_SIZE + TRAIN_SIZE + sum(size for size, *_ in _EXTRA.values())
    if unlabeled or len(done) != first_two:
        return 0
    known = classify.vectors(conn)
    model = classify.train(conn, known)
    pool = [t for t in _received_threads(conn) if t[0] not in done and t[1] in known]
    scores = model.predict_proba([known[t[1]] for t in pool])
    names = list(model.classes_)
    chosen: dict[str, tuple] = {}
    senders = Counter()
    for name, size in _LAST.items():
        if name and name not in names:  # 使用者改过类别
            continue
        rank = -scores[:, names.index(name)] if name else scores.max(axis=1)
        picked = 0
        for i in rank.argsort(kind="stable"):
            t = pool[i]
            address = parseaddr(t[2])[1].lower()
            if picked < size and t[0] not in chosen and senders[address] < MAX_LAST_PER_SENDER:
                senders[address] += 1
                picked += 1
                chosen[t[0]] = t
    extra = [(t, "train") for t in chosen.values()]
    random.shuffle(extra)
    _insert(conn, extra, len(done))
    return len(extra)


def create_test(conn: psycopg.Connection, rng: random.Random | None = None) -> int:
    """寄件人清单选完后，旧测试题改成训练，另外完全随机抽新的测试题。只做一次。"""
    done = {r[0] for r in conn.execute("SELECT thread_id FROM labeled_threads")}
    if len(done) != TEST_SIZE + TRAIN_SIZE + sum(size for size, *_ in _EXTRA.values()) + sum(_LAST.values()):
        return 0
    for table in ("labeled_threads", "sender_labels"):
        total, missing = conn.execute(f"SELECT count(*), count(*) - count(label) FROM {table}").fetchone()
        if missing or not total:
            raise LabelError("对话或寄件人还没标完，不能抽新的测试题")
    pool = [t for t in _received_threads(conn) if t[0] not in done]
    if len(pool) < NEW_TEST_SIZE:
        raise LabelError(f"没标过的对话不够 {NEW_TEST_SIZE} 个")
    chosen = (rng or random.Random()).sample(pool, NEW_TEST_SIZE)
    backup(conn)
    with conn.transaction():
        conn.execute("UPDATE labeled_threads SET split = 'train'")
        _insert(conn, [(t, "test") for t in chosen], len(done))
    return NEW_TEST_SIZE


def create_sample(conn: psycopg.Connection, rng: random.Random | None = None) -> None:
    """只抽一次。测试完全随机；训练在各种线索之间轮流抽。"""
    if conn.execute("SELECT 1 FROM labeled_threads LIMIT 1").fetchone():
        return
    rng = rng or random.Random()
    threads = _received_threads(conn)
    if not threads:
        raise LabelError("还没有信，请先执行 sync")
    rng.shuffle(threads)
    if len(threads) < TEST_SIZE + TRAIN_SIZE:  # 小 inbox：全部拿来标，不留测试题
        _insert(conn, [(t, "train") for t in threads], 0)
        return
    test, pool = threads[:TEST_SIZE], threads[TEST_SIZE:]

    groups: dict[str, list] = {}
    for t in pool:
        groups.setdefault(_hint(*t[2:]), []).append(t)
    train, leftover, senders = [], [], Counter()
    while len(train) < TRAIN_SIZE and any(groups.values()):
        for group in groups.values():
            while group and len(train) < TRAIN_SIZE:
                t = group.pop()
                address = parseaddr(t[2])[1].lower()
                if senders[address] < MAX_PER_SENDER:
                    senders[address] += 1
                    train.append(t)
                    break
                leftover.append(t)
    train += leftover[:TRAIN_SIZE - len(train)]

    chosen = [(t, "test") for t in test] + [(t, "train") for t in train]
    rng.shuffle(chosen)  # 混在一起标，看不出哪些是测试
    _insert(conn, chosen, 0)


def _merge_old_labels(conn: psycopg.Connection) -> None:
    """旧类别换成合并后的类别；换之前先备份原本的答案。"""
    if conn.execute("SELECT 1 FROM labeled_threads WHERE label = ANY(%s) LIMIT 1", [list(MERGED)]).fetchone():
        backup(conn)
        for old, new in MERGED.items():
            conn.execute("UPDATE labeled_threads SET label = %s WHERE label = %s", [new, old])


def review_job_replies(conn: psycopg.Connection) -> int:
    """「求职」界线改了：标题像求职、但没标成求职的，清掉答案重标。训练和测试用同样条件。"""
    rows = conn.execute(
        """SELECT l.thread_id, l.label, e.subject FROM labeled_threads l JOIN emails e USING (gmail_id)""").fetchall()
    if not rows or any(r[1] is None for r in rows):
        return 0  # 还有没标完的，先接着标，不重新清
    pattern = _EXTRA["求职"][2]
    ids = [r[0] for r in rows if r[1] != "求职" and pattern.search(r[2].casefold())]
    if ids:
        backup(conn)
        conn.execute("UPDATE labeled_threads SET label = NULL, labeled_at = NULL WHERE thread_id = ANY(%s)", [ids])
    return len(ids)


def printable(text: str) -> str:
    """去掉控制字元：邮件内容不能操控终端。"""
    return "".join(c for c in text if c == "\n" or not unicodedata.category(c).startswith("C"))


def _ask(count: int, read, write, keys: tuple[str, ...] = ("b", "q")) -> str:
    """回传 keys 其中一个，或 1 到 count 的数字。"""
    while True:
        answer = read("类别：").strip().lower()
        if answer in keys or (answer.isascii() and answer.isdigit() and 1 <= int(answer) <= count):
            return answer
        write(f"请输入 1 到 {count}，或 {'、'.join(keys)}")


def _loop(conn: psycopg.Connection, categories: dict[str, str], read, write) -> None:
    names = list(categories)
    menu = "  ".join(f"{i}.{name}" for i, name in enumerate(names, 1))
    write("同时符合几类时，选编号最小的：")
    for i, (name, about) in enumerate(categories.items(), 1):
        write(f"  {i:>2}. {name}：{about}")
    while True:
        done, total = conn.execute("SELECT count(label), count(*) FROM labeled_threads").fetchone()
        row = conn.execute(
            """SELECT l.thread_id, e.sender, e.subject, e.date, e.body_clean
               FROM labeled_threads l JOIN emails e USING (gmail_id)
               WHERE l.label IS NULL ORDER BY l.position LIMIT 1""").fetchone()
        if not row:
            write(f"\n全部标完了：{done}/{total}。")
            return
        thread_id, sender, subject, date, body = row
        write(f"\n{'=' * 70}\n[{done + 1}/{total}]  {date.astimezone():%Y-%m-%d}")
        write(printable(f"寄件人：{sender}\n标题：{subject}\n".replace("\r", "")))
        write(printable(body)[:700])
        write(f"{'-' * 70}\n{menu}\nb = 改上一个　q = 先停")
        answer = _ask(len(names), read, write)
        if answer == "q":
            return
        if answer == "b":
            conn.execute(
                """UPDATE labeled_threads SET label = NULL, labeled_at = NULL WHERE thread_id =
                   (SELECT thread_id FROM labeled_threads WHERE label IS NOT NULL
                    ORDER BY labeled_at DESC LIMIT 1)""")
        else:
            conn.execute(
                "UPDATE labeled_threads SET label = %s, labeled_at = clock_timestamp() WHERE thread_id = %s",
                [names[int(answer) - 1], thread_id])


def save(prefix: str, rows: list[tuple]) -> Path:
    BACKUP_DIR.mkdir(exist_ok=True)
    path = BACKUP_DIR / f"{prefix}-{dt.datetime.now():%Y%m%d-%H%M%S-%f}.enc"
    path.write_bytes(auth.cipher().encrypt(json.dumps(rows, ensure_ascii=False).encode()))
    return path


def newest(prefix: str) -> list | None:
    files = sorted(BACKUP_DIR.glob(f"{prefix}-*.enc"))
    if not files:
        return None
    try:
        return json.loads(auth.cipher().decrypt(files[-1].read_bytes()))
    except InvalidToken as e:
        raise LabelError("备份解不开（key 不对或档案损坏），目前的标记没有改动") from e


def backup(conn: psycopg.Connection) -> Path | None:
    rows = conn.execute(
        """SELECT thread_id, gmail_id, split, position, label, labeled_at::text
           FROM labeled_threads""").fetchall()
    return save("labels", rows) if any(r[4] for r in rows) else None


def backup_senders(conn: psycopg.Connection) -> Path | None:
    rows = conn.execute("SELECT address, position, label, labeled_at::text, learned FROM sender_labels").fetchall()
    return save("senders", rows) if any(r[2] for r in rows) else None


def restore(conn: psycopg.Connection) -> int:
    """用最新的备份取代目前的标记，包括寄件人的类别。"""
    rows, senders = newest("labels"), newest("senders")
    if rows is None:
        raise LabelError(f"找不到备份：{BACKUP_DIR}")
    backup(conn)
    backup_senders(conn)
    with conn.transaction(), conn.cursor() as cur:
        cur.execute("DELETE FROM labeled_threads")
        cur.executemany(
            """INSERT INTO labeled_threads (thread_id, gmail_id, split, position, label, labeled_at)
               VALUES (%s, %s, %s, %s, %s, %s)""", rows)
        if senders is not None:
            cur.execute("DELETE FROM sender_labels")
            cur.executemany("INSERT INTO sender_labels VALUES (%s, %s, %s, %s, %s)",
                            [(*r, False)[:5] for r in senders])  # 旧备份没有 learned
    _merge_old_labels(conn)
    return sum(r[4] is not None for r in rows)


def label_senders(conn: psycopg.Connection, categories: dict[str, str], read=input, write=print) -> None:
    """给对话最多的寄件人各选一个类别。清单只建立一次。"""
    subjects: dict[str, list[str]] = {}
    for _, _, sender, subject, *_ in _received_threads(conn):
        subjects.setdefault(parseaddr(sender)[1].lower(), []).append(subject)
    if not conn.execute("SELECT 1 FROM sender_labels LIMIT 1").fetchone():
        top = sorted(((len(v), k) for k, v in subjects.items() if k), key=lambda x: (-x[0], x[1]))[:TOP_SENDERS]
        with conn.transaction(), conn.cursor() as cur:
            cur.executemany("INSERT INTO sender_labels (address, position) VALUES (%s, %s)",
                            [(address, i) for i, (_, address) in enumerate(top)])
    names = [*categories, MIXED]
    menu = "  ".join(f"{i}.{name}" for i, name in enumerate(names, 1))
    try:
        while True:
            done, total = conn.execute("SELECT count(label), count(*) FROM sender_labels").fetchone()
            row = conn.execute(
                "SELECT address FROM sender_labels WHERE label IS NULL ORDER BY position LIMIT 1").fetchone()
            if not row:
                write(f"\n全部选完了：{done}/{total}。")
                return
            mine = subjects.get(row[0], [])
            different = sorted(set(mine))
            write(f"\n{'=' * 70}\n[{done + 1}/{total}]  " + printable(row[0]) + f"　共 {len(mine)} 个对话，随机几个标题：")
            for subject in random.sample(different, min(SUBJECTS_SHOWN, len(different))):
                write("  - " + printable(subject.replace("\n", " "))[:100])
            write(f"{'-' * 70}\n{menu}\nb = 改上一个　q = 先停")
            answer = _ask(len(names), read, write)
            if answer == "q":
                return
            if answer == "b":
                conn.execute(
                    """UPDATE sender_labels SET label = NULL, labeled_at = NULL WHERE address =
                       (SELECT address FROM sender_labels WHERE label IS NOT NULL
                        ORDER BY labeled_at DESC LIMIT 1)""")
            else:
                conn.execute("UPDATE sender_labels SET label = %s, labeled_at = clock_timestamp() WHERE address = %s",
                             [names[int(answer) - 1], row[0]])
    finally:
        if path := backup_senders(conn):
            write(f"已加密备份到：{path}")


def review_senders(conn: psycopg.Connection, categories: dict[str, str], read=input, write=print) -> None:
    """清单类别和逐封答案冲突的寄件人，由使用者重选。改完就不再冲突，所以停了再跑会自动接着。"""
    fixed = dict(conn.execute(
        "SELECT address, label FROM sender_labels WHERE label <> %s ORDER BY position", [MIXED]).fetchall())
    mine: dict[str, list[tuple]] = {address: [] for address in fixed}
    for thread_id, sender, subject, label in conn.execute(
            """SELECT l.thread_id, sender, subject, label FROM labeled_threads l JOIN emails USING (gmail_id)
               WHERE label IS NOT NULL AND split = 'train' ORDER BY position"""):  # 不能动测试题的答案
        address = parseaddr(sender)[1].lower()
        if address in mine:
            mine[address].append((thread_id, subject, label))
    todo = [a for a in fixed if any(t[2] != fixed[a] for t in mine[a])]
    if not todo:
        write("没有冲突的寄件人。")
        return
    backup(conn)
    backup_senders(conn)
    names = [*categories, MIXED]
    menu = "  ".join(f"{i}.{name}" for i, name in enumerate(names, 1))
    write("选一个类别 = 这个寄件人的信全部算这一类，下面不同的答案会一起改。\n"
          f"选「{MIXED}」= 他会寄几种信，下面的答案不变。")
    try:
        for i, address in enumerate(todo, 1):
            write(f"\n{'=' * 70}\n[{i}/{len(todo)}]  {printable(address)}　清单选的是：{fixed[address]}\n你逐封标的：")
            for _, subject, label in mine[address]:
                write(f"  - [{label}] " + printable(subject.replace("\n", " "))[:100])
            write(f"{'-' * 70}\n{menu}\nq = 先停")
            while True:
                answer = _ask(len(names), read, write, ("q",))
                if answer == "q":
                    return
                name = names[int(answer) - 1]
                change = [t[0] for t in mine[address] if t[2] != name] if name != MIXED else []
                if not change or read(f"会把 {len(change)} 个答案改成「{name}」。Enter 确认，n 重选：").strip().lower() != "n":
                    break
            with conn.transaction():
                conn.execute("UPDATE sender_labels SET label = %s, labeled_at = clock_timestamp() WHERE address = %s",
                             [name, address])
                conn.execute("UPDATE labeled_threads SET label = %s, labeled_at = clock_timestamp()"
                             " WHERE thread_id = ANY(%s)", [name, change])
        write(f"\n全部复查完了：{len(todo)} 个。")
    finally:
        backup(conn)
        if path := backup_senders(conn):
            write(f"已加密备份到：{path.parent}")


def run(conn: psycopg.Connection, categories: dict[str, str], read=input, write=print) -> None:
    clean.fill(conn)
    create_sample(conn)
    _merge_old_labels(conn)
    if extra := create_extra(conn):
        write(f"补抽了 {extra} 个对话，用来补足求职、订单和个人。")
    try:
        _loop(conn, categories, read, write)
    finally:
        if path := backup(conn):
            write(f"已加密备份到：{path}")
        done = conn.execute("SELECT count(label) FROM labeled_threads").fetchone()[0]
        if done < classify.ENOUGH:
            write(f"标了 {done} 个。满 {classify.ENOUGH} 个之前，run 会用笔电的 LLM 分类；满了才改用你教的分类器。")
