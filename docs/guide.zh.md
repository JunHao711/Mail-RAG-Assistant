# Mail-RAG-Assistant 使用手册

[English](guide.md) · 作品介绍和分数见 [README](../README.md)。这份是真邮箱的安装、指令和退出步骤。

放在自己机器上的 Gmail 助理，只给一个人、一个个人 Gmail 用。目标是帮忙分类、搜索和提醒，
邮件内容尽量不离开自己的机器。

**问题：** 求职、账单、学校、广告和通知混在一起，重要的信被埋掉，旧信也很难找。

**现在能做：自动分类、本机搜索，和问答并附来源。** 把最近 2 年的邮件复制到本机数据库，给每个对话分一个类别，
再给新信加上 `AI/` 开头的 Gmail label。分类全部在本机计算，邮件不会送给第三方 AI。

## 架构

```mermaid
flowchart LR
    G[(Gmail)] -- "读取" --> C[gmail.py<br/>唯一的 Gmail 出入口]
    C -- "只能加/移除 AI/ label" --> G
    subgraph 笔电
        K[~/.mail-pilot<br/>client secret、加密 key] --> A[auth.py]
        T[data/token.enc<br/>加密的 token] --> A
        A --> C
        C --> S[sync.py<br/>首次、增量、重新对齐]
        S --> P[parse.py<br/>取出栏位和文字]
        P --> M[sensitive.py<br/>关键字标记敏感信]
        S --> D[(Postgres<br/>Docker，只限本机)]
        S --> L[logs/<br/>只有 ID 和错误类型]
        D --> E[classify.py<br/>寄件人清单，其他用本机 AI]
        E --> Y[apply.py<br/>加 label、从更正学习]
        Y --> C
        D --> I[index.py + pdf.py<br/>切块、读 PDF、算向量]
        I --> D
        D --> Q[search.py<br/>按意思和关键字搜索]
        D --> R[report.py]
        R --> F[reports/<br/>不进 Git]
    end
    Y -. "只有错误说明" .-> N[Telegram]
```

邮件的同步是单向的：Gmail 是主本，本机是副本。在 Gmail 删掉的信，本机也会删，所以**它不是备份**。

## 安装

需要 [uv](https://docs.astral.sh/uv/)、Docker Desktop 和 [Ollama](https://ollama.com/download)，都要先打开。建议 32 GB 内存。以下在 PowerShell 执行。

1. 下载项目和笔电的模型（约 14 GB），安装套件，并建立数据库密码：

   ```powershell
   git clone https://github.com/JunHao711/Mail-RAG-Assistant.git
   cd Mail-RAG-Assistant
   ollama pull gpt-oss:20b
   uv sync
   Copy-Item .env.example .env
   uv run python -c "import secrets; print(secrets.token_hex(24))"
   ```

   把最后一行印出的字串填进 `.env` 的 `POSTGRES_PASSWORD=` 后面，要在第一次启动数据库之前填好。

2. 启动数据库（5433 port 已经有人用的话，在 `.env` 加 `MAILPILOT_PORT=5434`）：

   ```powershell
   docker compose up -d --wait
   ```

3. 建立 Google OAuth client：
   1. 用**要同步的那个 Gmail 帐号**登录 <https://console.cloud.google.com/auth/overview/personal>
   2. 建立新 project，Application type 选 **Desktop app**，然后下载 JSON。
   3. 在同一个 project 启用 [Gmail API](https://console.cloud.google.com/apis/library/gmail.googleapis.com)。
   4. 执行 `uv run python -m mailpilot auth`，它会建立 `~/.mail-pilot` 并告诉你 JSON 要放哪里。

   Personal mode 只有建立它的帐号能授权，不需要验证，token 也没有 7 天失效的限制。

4. 放好 JSON 后授权：

   ```powershell
   uv run python -m mailpilot auth
   ```

## 使用

| 指令（前面都加 `uv run python -m mailpilot`） | 作用 |
|---|---|
| `auth` | 打开浏览器授权（`gmail.modify`） |
| `auth-check` | 检查授权是否有效 |
| `gmail-check` | 检查连线，并数最近 2 年有几封信 |
| `sync` | 第一次拉取全部，之后只处理变化。中断后再执行一次就会接着跑 |
| `run --dry-run` | 同步并分类，只显示会加多少 label，不改 Gmail |
| `run` | 同步，学习你改过的 label，再给新信加 label。`--limit N` 限制数量；`--old` 连旧信也加，会先要你确认 |
| `undo-labels` | 拿掉系统加过的 label，你自己改过的不动 |
| `label-senders`、`review-senders` | 给常见寄件人选类别（会显示真实标题） |
| `index` | 更新搜索资料：切块、读 PDF、算向量，再检查最近 14 天的新信有没有想控制 AI 的内容。`run` 也会做；第一次要十几分钟 |
| `search "问题"` | 在本机搜索（会显示真实邮件）。会用笔电的 Ollama 重新排序，`--fast` 不用。可加 `--since`、`--until`、`--category`、`--sender` |
| `demo-load` | 把 `demo/mails.toml` 的 105 封假邮件放进独立的数据库 |
| `ask "问题" --demo` | 用假邮件回答问题，附来源。有填 `OPENROUTER_API_KEY` 就用 OpenRouter，不然用笔电的 Ollama |
| `ask "问题"` | 用真邮件回答，只用笔电的 Ollama（会显示真实邮件的内容）。每个来源附上打开 Gmail 原信的链接 |
| `ask "问题" --demo --agent` | 让模型自己选工具、查几次，并显示每一步。工具只能读，目前只能问假邮件 |
| `demo-eval` | 用假邮件跑 30 题考试，分开算找信和回答的分数，每题结果存到 `reports/`。`--agent` 用 agent 考，`--many` 改考 10 题要查多封信的题 |
| `eval-generate`、`eval-review`、`eval-recheck`、`eval-exam`、`eval-judge`、`eval-search` | 用本机的 Ollama 起草题库、逐题确认、重看来源重复寄过的题、比较有没有 reranking、判断没中的考试题有没有答案、用调参题测试搜索 |
| `telegram-test` | 检查 Telegram 通知设定 |
| `labels-restore` | 从最新的加密备份还原手动标记和题库 |
| `verify` | 比对 Gmail 和本机的信件 ID，不改任何东西 |
| `report` | 产生统计报告，存到 `reports/` |

- **不用先标信：** 手动标记不到 200 个时，由笔电的 LLM 看 `config.toml` 的类别说明来分。在作者的邮箱，100 封对 79 封；Enron 的公司 mail，60 封只对 40 封。「个人」和「求职」最容易错。想更准，就用 `label` 手动标，满 200 个后改用你教的分类器。
- **答案里的网址不能直接点：** 只显示来源的信里真的有的网址，写成 `hxxps://shop[.]example`。没有检查过网址安不安全。
- **改 label 就是在教它：** 在 Gmail 换掉 `AI/` label，下次 `run` 会记住。不会改回去。
- 出错通知（可以不填）：在 `.env` 填 `TELEGRAM_BOT_TOKEN`，传一句话给 bot，再执行 `telegram-test`。
- 首次同步受 Google 额度限制，每分钟约 90 封。
- 重开机后，先打开 Docker Desktop，再执行 `docker compose up -d --wait`。
- 设定值在 `config.toml`，密码在 `.env`。

测试只用假邮件和独立的 `mailpilot_test` 数据库，不碰真实邮箱（数据库要先启动）：

```powershell
uv run pytest
```

## 已知限制

- **本机的邮件没有加密。** 能登录这个 Windows 帐号的人就可能读到数据库。加密的只有 OAuth token，
  而且能读到 `~/.mail-pilot` 的人也能解开它。
- **`gmail.modify` 权限本身允许寄信和移到垃圾桶。** 程序只放行建立和加/移除 `AI/` label，有测试保证；
  但拿到 token 的人不受这个限制。
- **回答会出错。** 用 15 个陌生人的英文邮箱考 750 题，答对 81%，答错 12%。中文和马来文没有这样考过。
- **想控制 AI 的恶意信会漏掉。** 30 封测试信各问 3 次，90 次里被骗 3 次。付款前先看原信。正常的信偶尔也会被误挡，547 封里有 2 封。
- 笔电的模型要用约 16 GB 内存，建议电脑有 32 GB。一题约 20 秒。
- 分类会出错，估计整体约 84% 正确，陌生寄件人的信比较容易错。
- 在 Gmail 删掉或改名 `AI/` label 时，`run` 会停下来，以免误判成你把每封信的 label 都拿掉了。
- 敏感信靠中文、英文和马来文关键字判断，会误标，也可能漏掉写法特别的信。
- 附件档案不保存。只读文字型 PDF（10MB、20 页以内）；有密码的、扫描的和 Word、Excel 都不读。只有图片的信没有文字正文。信件同时有纯文字和 HTML 版本时，只存纯文字版本。
- 同步要手动执行。太久没同步时，Gmail 的变化记录会过期，程序会自动逐封重新对齐，1 万封约 40 分钟。
- 同一封信因内容问题失败 5 次后，不再重试；记录在 `sync_failures`。
- 改 Google 密码，或 6 个月没有使用，授权会失效，要重新执行 `auth`。
- log 超过 30 天会删除，但只在执行 `sync` 时清理。

## 退出方案

以下会永久删除本机资料，Gmail 里的邮件不受影响。

想移除 `AI/` label 的话，要在撤销授权**之前**执行 `undo-labels`，再到 Gmail 设定删除这些 label。

1. 在 <https://myaccount.google.com/connections> 撤销这个 app 的授权。
2. 在 Google Cloud Console 删除这个 project。
3. 在项目文件夹删除本项目的 container 和数据库：`docker compose down -v`
4. 删除 `C:\Users\<你>\.mail-pilot` 和整个项目文件夹（含 `data/`、`logs/`、`reports/`、`.env`）。
