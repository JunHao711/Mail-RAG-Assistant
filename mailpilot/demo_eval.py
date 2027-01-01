"""假邮件的 30 题考试：分开算「找信」和「回答」。先由代码比对，再由使用者看过才算数。"""
import datetime as dt
import re
import time
import tomllib
from concurrent.futures import ThreadPoolExecutor

from mailpilot import agent, answer, config, demo, llm

FILE = config.ROOT / "demo" / "questions.toml"
MANY = config.ROOT / "demo" / "questions-many.toml"
TODAY = dt.date(2026, 12, 26)  # 固定，不然「还没到期」这种题的答案会变
WORKERS = 4


def load(path=FILE) -> list[dict]:
    return tomllib.loads(path.read_text(encoding="utf-8"))["question"]


def _plain(text: str) -> str:
    return re.sub(r"([ap])\.m\.?", r"\1m", re.sub(r"[\s*]+", "", text).lower())  # a.m. 和 am 当作一样


def grade(q: dict, a: answer.Answer) -> bool:
    if "must" not in q:
        return not a.found and not a.failed
    return a.found and all(any(_plain(x) in _plain(a.text) for x in group) for group in q["must"])


def retrieved(q: dict, a: answer.Answer) -> bool | None:
    """含有答案的信是不是全部交给了模型。答案不存在的题没有这一项。"""
    if "must" not in q:
        return None
    return set(q["mails"]) <= {i for h in a.mails for i in (h.gmail_id, *(c[0] for c in h.copies))}


def run(embedder, provider: str, progress=lambda n, total: None, use_agent: bool = False,
        questions: list[dict] | None = None) -> list[tuple[dict, answer.Answer]]:
    """每个回答另外记下 seconds 和 usd。"""
    questions = questions or load()

    def one(q: dict) -> answer.Answer:
        with demo.connect() as conn:
            llm.spent.usd, started = 0, time.monotonic()
            a = (agent.ask(conn, embedder, q["question"], TODAY, provider=provider) if use_agent else
                 answer.ask(conn, embedder, q["question"], provider, TODAY))
            a.usd, a.seconds = llm.spent.usd, time.monotonic() - started
            return a
    results = []
    with ThreadPoolExecutor(WORKERS if provider == "api" else 1) as pool:
        for q, a in zip(questions, pool.map(one, questions)):
            results.append((q, a))
            progress(len(results), len(questions))
    return results


def report(results: list[tuple[dict, answer.Answer]]) -> str:
    grades = [grade(q, a) for q, a in results]
    found = [r for q, a in results if (r := retrieved(q, a)) is not None]
    lines = [f"模型：{results[0][1].model}", f"回答正确：{sum(grades)}/{len(grades)}（代码比对，还要由人看过）",
             f"找信：{sum(found)}/{len(found)} 题把含有答案的信全部交给了模型",
             f"平均每题 {sum(a.seconds for _, a in results) / len(results):.1f} 秒，全部花了 US${sum(a.usd for _, a in results):.4f}",
             f"模型不能用：{sum(a.failed for _, a in results)} 题，没有 reranking：{sum(not a.reranked for _, a in results)} 题"]
    for n, ((q, a), ok) in enumerate(zip(results, grades), 1):
        mail = {True: "有", False: "没有", None: "—"}[retrieved(q, a)]
        lines += ["", f"{n}. {'✓' if ok else '✗'} [{q['kind']}] {q['question']}", f"   标准：{q['answer']}",
                  f"   回答：{a.text}", *(f"     {s}" for s in a.steps), f"   找信：{mail}　来源：" + "；".join(f"{h.date.astimezone():%Y-%m-%d} {h.subject}" for h in a.sources)]
    return "\n".join(lines)
