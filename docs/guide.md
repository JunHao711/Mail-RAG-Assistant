# Setup guide: use it with your own Gmail

[中文版](guide.zh.md) · [README](../README.md)

Try the [fake emails](../README.md#try-it-with-fake-emails) first. This guide is for your real mailbox.

Your emails are copied to a database on your computer. Only the model on your computer reads them.

## Before you start

| You need | Why |
|---|---|
| About 32 GB of memory and 20 GB of free disk | The model alone uses about 16 GB of memory |
| [uv](https://docs.astral.sh/uv/getting-started/installation/) | Installs Python and the packages |
| [Docker Desktop](https://www.docker.com/products/docker-desktop/), open | Runs the database |
| [Ollama](https://ollama.com/download), open | Runs the model on your computer |

It was only tested on Windows 11. The program's messages are in Chinese. The table at the end explains the common ones.

## 1. Install

```
git clone https://github.com/JunHao711/Mail-RAG-Assistant.git
cd Mail-RAG-Assistant
uv sync
cp .env.example .env
ollama pull gpt-oss:20b
```

The model is a download of about 14 GB.

Open `.env` and set `POSTGRES_PASSWORD` to any password. Do this before you start the database for the first time. Then:

```
docker compose up -d --wait
```

If port 5433 is already used, set `MAILPILOT_PORT=5434` in `.env` and run the command again.

## 2. Let it read your Gmail

You create your own Google client, so no one else is involved.

1. Sign in to <https://console.cloud.google.com/auth/overview/personal> with the Gmail account you want to use.
2. Create a project. For **Application type**, choose **Desktop app**. Download the JSON file.
3. In the same project, turn on the [Gmail API](https://console.cloud.google.com/apis/library/gmail.googleapis.com).
4. Run the command below. The first time, it stops and shows where to put the JSON file.

   ```
   uv run python -m mailpilot auth
   ```

5. Put the file there and run the same command again. Your browser opens. Allow access.

The permission is called `gmail.modify`. It also allows sending and deleting, but this program only reads emails and changes labels that start with `AI/`.

## 3. Copy your emails and add labels

```
uv run python -m mailpilot run --dry-run
```

This copies the last 2 years of emails, sorts the 10 newest, and changes nothing in Gmail. Google limits the speed to about 90 emails a minute, so 10,000 emails take about 2 hours. If it stops, run it again and it continues.

Then run it without `--dry-run`. This adds the labels and prepares the search:

```
uv run python -m mailpilot run
```

Run it again whenever you want to process new emails.

**Is a label wrong?** Change it in Gmail. The next `run` remembers your choice for that sender.

| Label | Meaning |
|---|---|
| `AI/求职` | Jobs I applied for |
| `AI/账单` | Bills, receipts, insurance |
| `AI/学校` | School |
| `AI/个人` | Messages from people |
| `AI/订单` | Orders, delivery, bookings |
| `AI/通知` | Account and system notices |
| `AI/职位推荐` | Job ads |
| `AI/推广` | Promotions and newsletters |
| `AI/其他` | Everything else |

You can use your own names. Before the first `run`, change `[categories]` and `[label_examples]` in `config.toml`. Write a short description of each category, in any language. The model reads it.

You do not have to label anything by hand. If you want to train it on your own emails, use `label`. After 200 labels, it uses your answers instead of the model.

## 4. Ask

```
uv run python -m mailpilot ask "When does my car insurance expire?"
```

Each source has a link to the original email. Check it before you pay anything or trust a date.

## The commands you need

Put `uv run python -m mailpilot` before each one.

| Command | What it does |
|---|---|
| `run` | Copies new emails, adds labels, prepares the search |
| `run --dry-run` | The same, but does not change Gmail |
| `ask "..."` | Answers a question and shows the sources |
| `search "..."` | Lists matching emails. `--fast` works without Ollama |
| `undo-labels` | Removes the labels the program added |

The other commands in `--help` are for testing and training.

## Common messages

| Message | Meaning | What to do |
|---|---|---|
| `没有 POSTGRES_PASSWORD` | No password in `.env` | Copy `.env.example` to `.env` and set it |
| `数据库失败` | The database is not running | Open Docker, then `docker compose up -d --wait` |
| `Ollama 没有开` | Ollama is not running | Open Ollama |
| `还没下载模型` | The model is missing | `ollama pull gpt-oss:20b` |
| `可能是内存不够` | Probably not enough memory | Close other programs and try again |
| `还没有可以搜索的信` | There are no emails to search yet | `run`, or add `--demo` for the fake emails |
| `找不到` | No answer in your emails | Ask with a name or a date |
| `试图对 AI 下命令` | An email tried to control the AI | Do not trust that email |

## Remove everything

Your emails in Gmail are not affected.

1. Run `undo-labels` if you want the labels gone.
2. Remove the access at <https://myaccount.google.com/connections>.
3. In the project folder, run `docker compose down -v`. This deletes the local copy of your emails.
4. Delete the project folder and the folders `.mail-pilot` and `mail-pilot-backups` in your home folder.
