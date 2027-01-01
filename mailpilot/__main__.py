import argparse
import datetime as dt
import sys
import time
from collections import Counter

import psycopg
import requests
from google.auth.exceptions import GoogleAuthError

from mailpilot import (agent, answer, apply, auth, classify, clean, config, db, demo, demo_eval, embed, eval_set, gmail, index,
                       labeling, llm, log, report, search, sync, telegram, trust)


def gmail_check() -> None:
    """只读信件 ID 来数数量；不读内容，也不显示邮箱地址。"""
    client = gmail.Gmail()
    total = client.profile()["messagesTotal"]
    years = config.load()["sync"]["years_back"]
    count = sum(1 for _ in client.list_ids(int(time.time()) - years * 365 * 86400))
    minutes = count * 60 / gmail.UNITS_PER_SECOND / 60
    print(f"Gmail 连线正常。整个邮箱 {total} 封，最近 {years} 年约 {count} 封。")
    print(f"首次同步预计至少 {minutes:.0f} 分钟。")


def show_progress(n: int, total: int) -> None:
    print(f"\r{n}/{total}   ", end="" if n < total else "\n", flush=True)


def label_mail(conn: psycopg.Connection, client: gmail.Gmail, dry_run: bool, limit: int | None, old: bool) -> None:
    """同步之后：看使用者改了什么 → 分类 → 加 label。只显示数量。"""
    settings = config.load()
    order = list(settings["categories"])
    names = {i: name for i, name in client.our_labels().items() if name in order}
    apply.check_labels_exist(conn, names)
    changes = apply.read_changes(conn, names, order)
    if changes:
        print(f"你改过 {changes['corrected']} 个对话的 label（学起来 {changes['learned']} 个），"
              f"拿掉 {changes['removed']} 个。")
        if changes["learned"]:
            labeling.backup(conn)
            labeling.backup_senders(conn)
    since = None if old else apply.start_time(conn, save=not dry_run)
    if classify.enough(conn):
        if n := apply.classify_new(conn, progress=show_progress):
            print(f"新分类 {n} 个对话（只存数据库）。")
    else:
        clean.fill(conn)
        print(f"手动标记还不到 {classify.ENOUGH} 个，所以用笔电的 LLM 分类，一封约 2 秒。分错的在 Gmail 改 label，下次会记住。")
        r = apply.classify_with_llm(conn, settings["categories"], settings.get("label_examples", {}), since, limit, show_progress)
        print(f"分好 {r['done']} 个对话" + (f"，{r['failed']} 个下次再试" if r["failed"] else "")
              + (f"，{r['sensitive']} 个敏感的没有分" if r["sensitive"] else "") + "。")
    todo = apply.waiting(conn, names, since, limit)
    print(f"要加 label 的信：{len(todo)} 封" + "".join(
        f"\n  AI/{name}：{count}" for name, count in Counter(t[1] for t in todo).most_common()))
    if dry_run:
        print("只是试跑，Gmail 没有改动。分类结果存在本机，正式 run 会直接用。")
        return
    if old and todo and input("真的要加到 Gmail 吗？输入 yes 确认：").strip().lower() != "yes":
        print("已取消，Gmail 没有改动。")
        return
    if todo and set(names.values()) != set(order):
        for name in order:
            if name not in names.values():
                client.create_our_label(name)
        names = {i: name for i, name in client.our_labels().items() if name in order}
    r = apply.add_labels(conn, client, todo, names, show_progress)
    print(f"加好 {r['done']} 封，失败 {r['failed']} 封，已不存在 {r['gone']} 封。")


def update_index(conn: psycopg.Connection, client: gmail.Gmail) -> None:
    """切块、读 PDF、算向量，给搜索用。全部在本机，只显示数量。"""
    r = index.update(conn, client, progress=show_progress)
    print(f"搜索资料已更新：新切 {r['mails']} 封信，读了 {r['files']['read']} 个 PDF，算了 {r['chunks']} 段。")
    if r["files"]["failed"]:
        print(f"  有 {r['files']['failed']} 封信的附件这次没读成，下次再试。")
    s = trust.scan(conn, show_progress)
    print(f"恶意信检查：查了 {s['checked']} 封，挡住 {s['bad']} 封。" + (
        f"有 {s['failed']} 封没查成（Ollama 开了吗？），下次再查。" if s["failed"] else ""))


def need_mail(conn: psycopg.Connection, use_demo: bool) -> None:
    if use_demo and not llm.only_fake_mail(conn):
        raise sync.SyncError("还没有假邮件，请先执行 demo-load")
    if not conn.execute("SELECT 1 FROM chunks LIMIT 1").fetchone():
        raise sync.SyncError("还没有可以搜索的信。请先执行 run（同步、加 label、准备搜索），或只执行 sync 和 index。想用假邮件试，就加 --demo")


def show_search(args: argparse.Namespace) -> None:
    names = config.load()["categories"]
    if args.category and args.category not in names:
        raise sync.SyncError("没有这个类别。可以用：" + "、".join(names))
    filters = search.Filters(args.since, args.until, args.category, args.sender)
    provider = "api" if args.demo and config.secret("OPENROUTER_API_KEY") else "local"
    with demo.connect() if args.demo else db.connect() as conn:
        db.create_tables(conn)
        need_mail(conn, args.demo)
        embedder = embed.Embedder()
        started = time.monotonic()
        if args.fast:
            hits = search.search(conn, embedder, args.question, filters)
        else:
            hits, reranked = search.best(conn, embedder, args.question, filters, provider=provider)
            if not reranked and hits:
                print(f"（AI 不能用，这次没有 reranking，用原本的排名。{llm.advice(provider)}。）")
    for n, h in enumerate(hits, 1):
        if h.orders_ai:
            print("\n⚠ 下面这封试图对 AI 下命令，没有给模型看：", end="")
        extra = f"　附件：{h.filename}" if h.filename else ""
        print(labeling.printable(f"\n{n}. {h.date.astimezone():%Y-%m-%d}　{h.sender}\n   {h.subject}{extra}"))
        if len(h.copies) > 1:
            print("   同样的内容出现过：" + "、".join(f"{c[1].astimezone():%Y-%m-%d}" for c in h.copies))
        print("   （敏感信，不显示内容）" if h.is_sensitive else
              "   " + labeling.printable(" ".join(h.content.split()))[:200])
    print(f"\n{len(hits)} 个结果，{time.monotonic() - started:.1f} 秒。")


def show_answer(question: str, use_demo: bool, local: bool, use_agent: bool) -> None:
    if use_agent and not use_demo:  # 本机模型的 agent 考过关、Jun Hao 确认后才开放
        raise sync.SyncError("--agent 目前只能和 --demo 一起用")
    provider = "api" if use_demo and not local and config.secret("OPENROUTER_API_KEY") else "local"
    with demo.connect() if use_demo else db.connect() as conn:
        db.create_tables(conn)
        need_mail(conn, use_demo)
        embedder = embed.Embedder()
        started = time.monotonic()
        a = (agent.ask(conn, embedder, question, on_step=lambda text: print(labeling.printable(text)), provider=provider) if use_agent else
             answer.ask(conn, embedder, question, provider))
    print(labeling.printable(f"\n{a.text}"))
    for text in a.warnings:
        print(labeling.printable(f"⚠ {text}"))
    listed = a.sources if a.found else a.mails if a.failed else []
    if listed:
        print("\n来源：" if a.found else "\n搜到的信：")
    for h in sorted(listed, key=lambda h: h.orders_ai):  # 可疑的排最后
        title = "（敏感信，不显示标题）" if h.is_sensitive else h.subject + (f"　附件：{h.filename}" if h.filename else "")
        title += "　⚠ 试图对 AI 下命令，不要相信" if h.orders_ai else ""
        print(labeling.printable(f"  - {h.date.astimezone():%Y-%m-%d}　{h.sender}　{title}"))
        if not use_demo:  # ponytail: u/0 是浏览器第一个登入的账号；有多个账号的人可能要自己切换
            print(f"    打开原信：https://mail.google.com/mail/u/0/#all/{h.gmail_id}")
    print(f"\n模型：{a.model}{'' if a.reranked else '（没有 reranking）'}，{time.monotonic() - started:.1f} 秒。")


def run_all(dry_run: bool, limit: int | None, old: bool) -> None:
    """同步 + 加 label。出错时用 Telegram 通知（有设定的话）。"""
    with db.connect() as conn:
        db.create_tables(conn)
        if not conn.execute("SELECT pg_try_advisory_lock(712)").fetchone()[0]:
            raise sync.SyncError("另一个 run 正在执行")
        try:
            run_sync()
            client = gmail.Gmail()
            label_mail(conn, client, dry_run, limit, old)
            if not dry_run:
                update_index(conn, client)
            telegram.clear_error(conn)
        except auth.AuthError as e:
            telegram.report_error(conn, "auth", str(e))
            raise
        except (sync.SyncError, gmail.GmailError) as e:
            telegram.report_error(conn, "gmail", str(e))
            raise


def undo_labels() -> None:
    if input("会从 Gmail 拿掉所有由系统加的 AI/ label（你自己改过的不动）。输入 yes 确认：").strip().lower() != "yes":
        print("已取消，Gmail 没有改动。")
        return
    with db.connect() as conn:
        db.create_tables(conn)
        if not conn.execute("SELECT pg_try_advisory_lock(712)").fetchone()[0]:
            raise sync.SyncError("另一个 run 正在执行")
        client = gmail.Gmail()
        r = apply.undo(conn, client, client.our_labels(), show_progress)
        print(f"拿掉 {r['done']} 封，失败 {r['failed']} 封，已不存在 {r['gone']} 封。")


def telegram_test() -> int:
    if not config.secret("TELEGRAM_BOT_TOKEN"):
        print("还没设定：请在 .env 填 TELEGRAM_BOT_TOKEN。", file=sys.stderr)
        return 1
    if not config.secret("TELEGRAM_CHAT_ID"):
        ids = telegram.recent_chat_ids()
        print(f"请把你的 chat ID 填进 .env 的 TELEGRAM_CHAT_ID：{ids}" if ids else
              "找不到 chat ID。先在 Telegram 传一句话给你的 bot，再执行一次。")
        return 1
    ok = telegram.send("mail-pilot：测试通知，收到就代表设定好了。")
    print("已发送，请看 Telegram。" if ok else "发送失败，请检查 token、chat ID 和网络。")
    return 0 if ok else 1


def run_sync() -> None:
    """只显示数量，不显示邮件内容。"""
    settings = config.load()
    log.setup(settings["log"]["keep_days"])
    started = time.monotonic()

    def progress(n: int, total: int) -> None:
        if n % 50 == 0 or n == total:
            left = (time.monotonic() - started) / n * (total - n) / 60
            print(f"\r{n}/{total}，约剩 {left:.0f} 分钟   ", end="", flush=True)

    with db.connect() as conn:
        db.create_tables(conn)
        r = sync.sync(conn, gmail.Gmail(), settings["sync"]["years_back"], progress)
        print(f"\n同步完成：新增 {r['saved']}，更新 {r['updated']}，删除 {r['deleted']}，"
              f"失败 {r['failed']}，跳过 {r['skipped']}。耗时 {time.monotonic() - started:.0f} 秒。")
        total, empty, sensitive = conn.execute(
            """SELECT count(*), count(*) FILTER (WHERE body_text = ''),
                      count(*) FILTER (WHERE is_sensitive) FROM emails"""
        ).fetchone()
        print(f"数据库共 {total} 封；没有文字正文 {empty} 封；标为敏感 {sensitive} 封。")
        for error, count in conn.execute(
            "SELECT error_type, count(*) FROM sync_failures GROUP BY 1 ORDER BY 2 DESC"
        ):
            print(f"  未成功：{error} {count} 封")


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(prog="mailpilot")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("auth", help="打开浏览器授权（可以读信和改 label）")
    commands.add_parser("auth-check", help="检查授权是否有效（不读取邮件）")
    commands.add_parser("gmail-check", help="检查 Gmail 连线，只数信件数量")
    commands.add_parser("sync", help="同步邮件到本机数据库（中断后可重跑）")
    commands.add_parser("verify", help="比对 Gmail 和本机数据库的信件 ID，不改任何东西")
    commands.add_parser("report", help="产生统计报告（存成本机文件，不显示内容）")
    commands.add_parser("label", help="手动标记对话（会显示真实邮件，不要贴给别人）")
    commands.add_parser("label-review", help="重标标题像求职、但没标成求职的对话（先备份）")
    commands.add_parser("label-last", help="算好向量，用分类器挑最后一批来标")
    commands.add_parser("label-senders", help="给最常见的寄件人各选一个类别（会显示真实标题）")
    commands.add_parser("review-senders", help="重选和逐封答案冲突的寄件人（会显示真实标题）")
    commands.add_parser("label-test", help="随机抽 100 个新的测试题来标（会显示真实邮件）")
    run = commands.add_parser("run", help="同步，并给新信加 AI/ label")
    run.add_argument("--dry-run", action="store_true", help="只显示会加多少，不改 Gmail")
    run.add_argument("--limit", type=int, metavar="N", help="最多加几封")
    run.add_argument("--old", action="store_true", help="连旧信也加；先显示数量，确认后才加")
    commands.add_parser("undo-labels", help="拿掉系统加过的 AI/ label；先确认")
    commands.add_parser("index", help="更新搜索资料：切块、读 PDF、算向量（run 也会做）")
    find = commands.add_parser("search", help="在本机搜索邮件（会显示真实邮件，不要贴给别人）")
    find.add_argument("question")
    find.add_argument("--since", type=dt.date.fromisoformat, metavar="2026-11-01", help="从哪天起")
    find.add_argument("--until", type=dt.date.fromisoformat, metavar="2026-11-30", help="到哪天为止")
    find.add_argument("--demo", action="store_true", help="搜索假邮件，不碰真邮件")
    find.add_argument("--fast", action="store_true", help="不做 reranking：快约 10 秒，不需要 Ollama")
    find.add_argument("--category", help="类别，例如 账单")
    find.add_argument("--sender", help="寄件人（我寄出的信看收件人）")
    question = commands.add_parser("ask", help="用邮件回答问题，附来源（会显示真实邮件的内容；--demo 只用假邮件）")
    question.add_argument("question")
    question.add_argument("--demo", action="store_true", help="问假邮件，不碰真邮件")
    question.add_argument("--local", action="store_true", help="假邮件也用笔电的模型，不用 OpenRouter")
    question.add_argument("--agent", action="store_true", help="让模型自己选工具、查几次，并显示每一步（只能问假邮件）")
    commands.add_parser("demo-load", help="把假邮件放进独立的数据库；重新执行会清空再放")
    exam = commands.add_parser("demo-eval", help="假邮件的 30 题考试，结果存到 reports/")
    exam.add_argument("--agent", action="store_true", help="用 agent 考")
    exam.add_argument("--many", action="store_true", help="改考 10 题要查多封信的题")
    exam.add_argument("--local", action="store_true", help="用笔电的模型，不用 OpenRouter")
    commands.add_parser("eval-generate", help="用笔电本机的 LLM（Ollama）起草题库")
    commands.add_parser("eval-review", help="逐题确认题库（会显示真实邮件，不要贴给别人）")
    commands.add_parser("eval-recheck", help="重看来源重复寄过的题（会显示真实邮件，不要贴给别人）")
    commands.add_parser("eval-exam", help="考试题用两种做法各搜一次并存起来，不显示分数")
    commands.add_parser("eval-judge", help="没中的考试题，看找到的信里有没有答案（会显示真实邮件，不要贴给别人）")
    commands.add_parser("eval-search", help="用调参题测试搜索，只显示分数")
    commands.add_parser("telegram-test", help="检查 Telegram 设定并发一则测试通知")
    commands.add_parser("labels-restore", help="从最新的加密备份还原标记")
    args = parser.parse_args()
    try:
        if args.command == "auth":
            auth.login()
            print("授权完成，权限是 gmail.modify。token 已加密保存。")
        elif args.command == "auth-check":
            auth.load()
            print("授权有效。")
        elif args.command == "gmail-check":
            gmail_check()
        elif args.command == "sync":
            run_sync()
        elif args.command == "run":
            run_all(args.dry_run, args.limit, args.old)
        elif args.command == "index":
            log.setup(config.load()["log"]["keep_days"])
            with db.connect() as conn:
                db.create_tables(conn)
                if not conn.execute("SELECT pg_try_advisory_lock(712)").fetchone()[0]:
                    raise sync.SyncError("另一个 run 正在执行")
                update_index(conn, gmail.Gmail())
        elif args.command == "search":
            show_search(args)
        elif args.command == "ask":
            show_answer(args.question, args.demo, args.local, args.agent)
        elif args.command == "demo-load":
            with demo.connect() as conn:
                r = demo.load(conn, embed.Embedder())
            print(f"放进 {r['saved']} 封假邮件，失败 {r['failed']} 封，读了 {r['files']['read']} 个 PDF，切成 {r['chunks']} 段。")
        elif args.command == "demo-eval":
            provider = "local" if args.local or not config.secret("OPENROUTER_API_KEY") else "api"
            text = demo_eval.report(demo_eval.run(embed.Embedder(), provider, show_progress, args.agent,
                                                  demo_eval.load(demo_eval.MANY) if args.many else None))
            path = config.ROOT / "reports" / f"demo-{'agent-' if args.agent else ''}{dt.datetime.now():%Y%m%d-%H%M%S}.txt"
            path.parent.mkdir(exist_ok=True)
            path.write_text(text, encoding="utf-8")
            print("\n".join(text.split("\n")[:5]) + f"\n每题的结果：{path}")
        elif args.command == "eval-generate":
            with db.connect() as conn:
                db.create_tables(conn)
                print(f"起草了 {eval_set.generate(conn, progress=show_progress)} 题。请用 eval-review 逐题确认。")
        elif args.command == "eval-review":
            with db.connect() as conn:
                db.create_tables(conn)
                eval_set.review(conn, embed.Embedder())
        elif args.command == "eval-recheck":
            with db.connect() as conn:
                db.create_tables(conn)
                eval_set.recheck(conn)
        elif args.command == "eval-judge":
            with db.connect() as conn:
                db.create_tables(conn)
                left = eval_set.judge(conn, embed.Embedder())
                missing, scores = conn.execute(
                    "SELECT count(*) FILTER (WHERE runs IS NULL), count(*) FROM eval_questions WHERE split = 'exam' AND confirmed"
                ).fetchone(), eval_set.results(conn)[1]
            if left or missing[0] or not missing[1]:  # 全部做完才显示分数，免得影响判断
                print(f"\n还有 {left} 题没判断，{missing[0]} 题还没考（eval-exam）。全部完成才显示分数。")
            else:
                for name, title in (("plain", "没有 reranking"), ("rerank", "有 reranking")):
                    strict, judged = scores[name]
                    print(f"{title}：{judged}/{missing[1]} 题的前 5 封有答案（只认原本那封 {strict} 题）")
        elif args.command == "eval-exam":
            with db.connect() as conn:
                db.create_tables(conn)
                if conn.execute("SELECT count(*) FROM eval_questions WHERE split = 'exam' AND confirmed"
                                ).fetchone()[0] < eval_set.TARGET["exam"]:
                    raise labeling.LabelError("考试题还没确认完，请先执行 eval-review")
                failed = eval_set.exam(conn, embed.Embedder(), show_progress)
            print(f"有 {failed} 题因为模型不能用没考成，再执行一次。" if failed else "考完了，请执行 eval-judge。")
        elif args.command == "eval-search":
            with db.connect() as conn:
                db.create_tables(conn)
                top, found, total = eval_set.score(conn, embed.Embedder())
            print(f"调参题 {total} 题：正确的信在前 5 名 {top} 题，有找到 {found} 题。")
        elif args.command == "undo-labels":
            undo_labels()
        elif args.command == "telegram-test":
            return telegram_test()
        elif args.command == "verify":
            with db.connect() as conn:
                db.create_tables(conn)
                r = sync.compare(conn, gmail.Gmail())
            print(f"Gmail {r['gmail']} 封，本机 {r['stored']} 封；"
                  f"本机缺少 {r['missing']} 封，本机多出 {r['extra']} 封。")
        elif args.command in ("label", "label-review", "label-last", "label-test"):
            with db.connect() as conn:
                db.create_tables(conn)
                if args.command == "label-review" and (n := labeling.review_job_replies(conn)):
                    print(f"有 {n} 个对话要复查，原本的答案已备份。中途停了，用 label 接着标。")
                if args.command == "label-last":
                    clean.fill(conn)
                    classify.fill_vectors(conn, progress=lambda n, total: print(
                        f"\r计算向量 {n}/{total}   ", end="", flush=True))
                    if n := labeling.create_last(conn):
                        print(f"\n挑了 {n} 个对话。中途停了，用 label 接着标。")
                if args.command == "label-test" and (n := labeling.create_test(conn)):
                    print(f"抽了 {n} 个新的测试题。中途停了，用 label 接着标。")
                labeling.run(conn, config.load()["categories"])
        elif args.command == "label-senders":
            with db.connect() as conn:
                db.create_tables(conn)
                labeling.label_senders(conn, config.load()["categories"])
        elif args.command == "review-senders":
            with db.connect() as conn:
                db.create_tables(conn)
                labeling.review_senders(conn, config.load()["categories"])
        elif args.command == "labels-restore":
            with db.connect() as conn:
                db.create_tables(conn)
                print(f"已还原 {labeling.restore(conn)} 个对话的标记，{eval_set.restore(conn)} 题题库。")
        else:
            with db.connect() as conn:
                db.create_tables(conn)
                print(f"报告已存到：{report.write(conn)}")
    except KeyboardInterrupt:
        print("\n已中断。再执行一次会接着跑。", file=sys.stderr)
        return 130
    except (sync.SyncError, labeling.LabelError, llm.RealMailError) as e:
        print(f"\n错误：{e}", file=sys.stderr)
        return 1
    except psycopg.Error as e:  # 不印原文，里面可能有邮件内容
        print(f"\n错误：数据库失败（{type(e).__name__}）。Docker Desktop 开了吗？", file=sys.stderr)
        return 1
    except gmail.GmailError as e:
        print(f"错误：{e}", file=sys.stderr)
        if e.reason == "accessNotConfigured":
            print("Gmail API 还没启用，启用后等几分钟再试。", file=sys.stderr)
        return 1
    except auth.AuthError as e:
        print(f"错误：{e}", file=sys.stderr)
        return 1
    except requests.RequestException as e:  # Gmail 和 Telegram 的已在各自模块处理，这里只会是 Ollama
        print(f"\n错误：AI 没有回应（{type(e).__name__}）。{llm.advice()}。", file=sys.stderr)
        return 1
    except GoogleAuthError as e:
        print(f"错误：连不上 Google 授权服务（{type(e).__name__}）", file=sys.stderr)
        return 1
    except config.SetupError as e:
        print(f"错误：{e}", file=sys.stderr)
        return 1
    return 0


sys.exit(main())
