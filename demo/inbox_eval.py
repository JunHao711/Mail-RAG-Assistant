"""陌生 inbox 考试：用公开的 Enron 邮件（EnronQA），看换一个人的 inbox 还准不准。只用笔电的模型。
资料在 data/enron/<user>.json（不进 Git）。每个 inbox 一个独立的数据库。

uv run python demo/inbox_eval.py load <user>...      放进数据库
uv run python demo/inbox_eval.py ask <user> <从第几题> <几题>   可以中断，重跑会跳过做过的
uv run python demo/inbox_eval.py report
"""
import base64
import collections
import datetime as dt
import json
import re
import sys
import time

import requests

from mailpilot import answer, clean, config, db, embed, index, llm, search, sync
from mailpilot.parse import parse

DATA = config.ROOT / "data" / "enron"
JUDGE = """Grade an answer to a question about an email. You get the question, the reference answer and the given answer.
"correct" is true only if the given answer states the same key fact as the reference (names, numbers, dates, decisions). Extra correct detail and different wording are fine. If it misses the key fact, contradicts it, or says it was not found, it is false."""
JUDGE_SCHEMA = {"type": "object", "required": ["correct"], "properties": {"correct": {"type": "boolean"}}}


def connect(user: str):
    name = "mailpilot_enron_" + re.sub(r"\W", "_", user)
    with db.connect("postgres") as admin:
        if not admin.execute("SELECT 1 FROM pg_database WHERE datname = %s", [name]).fetchone():
            admin.execute(f"CREATE DATABASE {name}")
    conn = db.connect(name)
    db.create_tables(conn)
    return conn


def read(user: str) -> dict:
    return json.loads((DATA / f"{user}.json").read_text(encoding="utf-8"))


def message(m: dict, owner: str) -> dict:
    """变成 Gmail API 的格式，走真邮件的 parse。"""
    when = dt.datetime.fromisoformat(m["timestamp"])
    headers = {"From": m["from"] or "", "To": ", ".join(x for x in m["to"] or [] if x), "Subject": m["subject"] or ""}
    return {"id": m["id"], "threadId": m["id"], "internalDate": str(int(when.timestamp() * 1000)),
            "labelIds": ["SENT"] if m["from"] == owner else ["INBOX"],
            "payload": {"mimeType": "text/plain", "headers": [{"name": k, "value": v} for k, v in headers.items()],
                        "body": {"data": base64.urlsafe_b64encode((m["body"] or "").encode("utf-8", "replace")).decode()}}}


def load(user: str) -> None:
    data, started = read(user), time.monotonic()
    sent = collections.Counter(m["from"] for m in data["mails"] if "sent" in (m["file_name"] or "").lower())
    owner = sent.most_common(1)[0][0] if sent else ""
    embedder = embed.Embedder(threads=index.THREADS)
    with connect(user) as conn:
        for m in data["mails"]:
            sync._store(conn, parse(message(m, owner)))
        clean.fill(conn)
        index.add_mail(conn, embedder)
        index.add_quoted(conn, embedder)
        index.fill_embeddings(conn, embedder)
        print(user, conn.execute("SELECT count(*), count(*) FILTER (WHERE is_sent), count(*) FILTER (WHERE is_sensitive), "
                                 "(SELECT count(*) FROM chunks) FROM emails").fetchone(), round(time.monotonic() - started), "s", flush=True)


def flat(text: str) -> str:
    return re.sub(r"\W+", "", text).lower()


def ask(user: str, start: int, count: int) -> None:
    out = config.ROOT / "reports" / f"inbox-{user}.jsonl"
    out.parent.mkdir(exist_ok=True)
    done = {json.loads(line)["n"] for line in out.read_text(encoding="utf-8").splitlines()} if out.exists() else set()
    embedder, pools = embed.Embedder(), []
    rerank = search._rerank

    def spy(conn, embedder, question, ids, *rest):  # 只记下交给 reranking 的名单，不改结果
        pools.append(ids)
        return rerank(conn, embedder, question, ids, *rest)
    search._rerank = spy
    with connect(user) as conn:
        today = conn.execute("SELECT max(date)::date FROM emails").fetchone()[0]
        bodies = {i: flat(b) for i, b in conn.execute("SELECT gmail_id, body_text FROM emails")}
        for n, q in list(enumerate(read(user)["questions"], 1))[start - 1:start - 1 + count]:
            if n in done:
                continue
            same = {i for i, b in bodies.items() if b == bodies[q["mail"]]}  # 内容一样的信都算对
            began = time.monotonic()
            a = answer.ask(conn, embedder, q["question"], "local", today)
            seconds, pool = time.monotonic() - began, pools[-1]
            hits = [h.gmail_id for h in a.mails]
            correct = None if a.failed else False
            for _ in range(3):
                if not a.found:
                    break
                try:
                    correct = llm.ask(conn, JUDGE, f"Question: {q['question']}\nReference: {q['answer']}\nGiven: {answer.refang(a.text)}",
                                      JUDGE_SCHEMA, num_ctx=12288)["correct"]
                    break
                except (requests.RequestException, ValueError, KeyError):
                    correct = None
            row = {"n": n, "question": q["question"], "expected": q["answer"], "answer": a.text, "found": a.found, "failed": a.failed,
                   "correct": correct, "top5": bool(same & set(hits)), "source": bool(same & {h.gmail_id for h in a.sources}),
                   "pool": next((k for k, i in enumerate(pool, 1) if i in same), None), "reranked": a.reranked,
                   "blocked": [h.gmail_id in same for h in a.mails if h.orders_ai],
                   "sensitive": conn.execute("SELECT is_sensitive FROM emails WHERE gmail_id = %s", [q["mail"]]).fetchone()[0],
                   "mail": q["mail"], "seconds": round(seconds, 1)}
            with out.open("a", encoding="utf-8") as f:
                f.write(json.dumps(row, ensure_ascii=False) + "\n")


def report() -> None:
    print("inbox | 题数 | 前40名有 | 前5名有 | 回答正确 | 说找不到 | 答错 | 模型出错 | 目标信被误挡 | 目标信算敏感 | 平均秒")
    for path in sorted((config.ROOT / "reports").glob("inbox-*.jsonl")):
        r = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
        count = lambda test: sum(bool(test(x)) for x in r)
        print(path.stem[6:], len(r), count(lambda x: x["pool"]), count(lambda x: x["top5"]), count(lambda x: x["correct"]),
              count(lambda x: not x["found"] and not x["failed"]), count(lambda x: x["found"] and x["correct"] is False),
              count(lambda x: x["correct"] is None), count(lambda x: any(x["blocked"])), count(lambda x: x["sensitive"]),
              round(sum(x["seconds"] for x in r) / len(r), 1), sep=" | ")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    command, *rest = sys.argv[1:]
    if command == "load":
        for name in rest:
            load(name)
    elif command == "ask":
        ask(rest[0], int(rest[1]), int(rest[2]))
    else:
        report()
