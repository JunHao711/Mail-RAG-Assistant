# Mail-RAG-Assistant

An email assistant for my own Gmail. I can search my emails, ask questions, and get answers with sources. My real emails never go to a third-party AI.

The Python package is called `mailpilot`.

![Demo: four questions answered on a fake mailbox](docs/images/demo.gif)

*Real output on fake emails, with the waiting time shortened. The program's messages are in Chinese: 来源 = sources, 找不到 = not found.*

## Problem

My inbox was very messy. Everything was mixed together with no labels, so it was hard to find things I needed, like a bill.

## What it does

- **Search** emails and PDF attachments, by keyword and by meaning.
- **Answer questions** and show which emails the answer came from.
- **Say "not found"** when there is no valid source.
- **Block emails that try to control the AI.** They are not used in answers, and I get a warning.
- **Show web links safely:** only links that are in the source email, and not clickable.
- **Add Gmail labels** when I run a command, and learn when I correct one.
- **Use an agent** for questions that need many emails, like a total. It works on fake emails only.

## How it works

![How one question is answered](docs/images/how-it-works.png)

| Emails | Model |
|---|---|
| Fake | `gpt-6-luna`, through OpenRouter |
| Real | `gpt-oss:20b`, on my laptop |

Before every request to OpenRouter, the code checks the whole database. If one email is not fake, it blocks the request.

The picture leaves out one step: the code and an LLM check for malicious emails before the AI answers.

More: [design and decisions](docs/design.md).

## Folder structure

```
Mail-RAG-Assistant/
├── mailpilot/       main program
├── tests/           automated tests
├── demo/            fake emails, malicious test emails and test questions
├── docs/            design, test results, setup guide, images
├── config.toml      settings: labels, chunk size, OpenRouter model
├── compose.yaml     starts the database in Docker
├── pyproject.toml   Python packages (exact versions in uv.lock)
└── .env.example     empty template for passwords and keys
```

These are created on my laptop and are not on GitHub:

| Path | What is inside |
|---|---|
| `.env` | Database password and API keys |
| `data/` | Encrypted Gmail token |
| `models/` | Two small models: `multilingual-e5-small` turns text into numbers, `opus-mt-zh-en` translates Chinese questions into English |
| `logs/` | Run logs, without email content |
| `reports/` | Reports and test results |
| `~/.mail-pilot/` | Encryption key and Google client file |
| `~/mail-pilot-backups/` | Encrypted backups of my labels and test questions |

The emails are in the Docker database, not in this folder.

Inside `mailpilot/`:

| Job | Files |
|---|---|
| Commands | `__main__.py` |
| Gmail and sync | `auth.py`, `gmail.py`, `sync.py`, `parse.py` |
| Clean emails, mark sensitive ones | `clean.py`, `sensitive.py` |
| Labels | `labeling.py`, `classify.py`, `apply.py` |
| Prepare for search | `index.py`, `pdf.py`, `embed.py` |
| Search and answer | `translate.py`, `search.py`, `answer.py`, `agent.py` |
| Find malicious emails | `trust.py` |
| Choose the AI model | `llm.py`, `ollama.py` |
| Tests of search and answers | `eval_set.py` (real emails), `demo_eval.py` and `demo.py` (fake emails) |
| Other | `config.py`, `db.py`, `schema.sql`, `log.py`, `report.py`, `telegram.py` |

## Results

Can it answer questions about a mailbox it has never seen? I tested 15 mailboxes from the public Enron emails, 50 questions each, with the laptop model.

| 750 questions | Score | My target |
|---|---|---|
| Correct | **81%** (610) | at least 80% ✅ |
| Wrong | **12%** (90) | at most 10% ❌ |
| Said "not found" | 7% (50) | – |

Other tests:

| Test | Score |
|---|---|
| My real emails: is the right email in the top 5? | 27/30 |
| My real emails: is the answer correct? (older version) | 28/30 |
| Fake emails: is the answer correct? (first run) | 29/30 |
| 30 malicious emails, asked 3 times each: was the AI tricked? | 3 of 90 (38 of 90 with the first version of the check) |

- **The target is not fully met.** Wrong answers are still above 10%.
- **Scores differ by person.** The best mailbox got 90% and the worst got 68%.
- **The laptop model also marked the Enron answers**, so some marks are wrong.
- **The AI can still be tricked.** Check the original email before you pay anything.

More: [all scores and limits](docs/eval.md).

## Try it with fake emails

You do not need a Gmail account. You need:

- [uv](https://docs.astral.sh/uv/getting-started/installation/) and [Docker Desktop](https://www.docker.com/products/docker-desktop/) (open it first)
- an OpenRouter API key, **or** [Ollama](https://ollama.com/download) and about 32 GB of memory

1. Install:

   ```
   git clone https://github.com/JunHao711/Mail-RAG-Assistant.git
   cd Mail-RAG-Assistant
   uv sync
   cp .env.example .env
   ```

2. Open `.env`. Set `POSTGRES_PASSWORD` to any password, and `OPENROUTER_API_KEY` to your key.

   No key? Leave it empty and download the local model (about 14 GB):

   ```
   ollama pull gpt-oss:20b
   ```

3. Start the database and load the 105 fake emails. The first run also downloads two small models (about 600 MB).

   ```
   docker compose up -d --wait
   uv run python -m mailpilot demo-load
   ```

4. Ask a question:

   ```
   uv run python -m mailpilot ask "When does my motor insurance expire?" --demo
   ```

5. Ask the agent for a total:

   ```
   uv run python -m mailpilot ask "How much did my Telkita bills from January to June 2026 come to in total?" --demo --agent
   ```

With the local model, the agent is weaker: it got 6 or 7 of 10 questions right.

If port 5433 is already used, set `MAILPILOT_PORT=5434` in `.env`.

## Use it with your own Gmail

Follow the [setup guide](docs/guide.md) ([中文](docs/guide.zh.md)). You do not have to label any emails first. These are the commands you need:

| Command | What it does |
|---|---|
| `run` | Copies new emails, adds labels, prepares the search |
| `run --dry-run` | The same, but does not change Gmail |
| `ask "..."` | Answers a question and shows the sources |
| `search "..."` | Lists matching emails |
| `undo-labels` | Removes the labels the program added |

## Run the tests

```
uv run pytest
```

The tests use fake emails and a fake model. The database must be running.

## Known limits

- It cannot read scanned PDFs, Word or Excel files.
- It was tested on other people's mailboxes in English only.
- About 1 in 8 answers is wrong. Always check the source.
- It can miss a malicious email.
- One question takes about 20 seconds with the laptop model.
- Labels are often wrong. Without training, the laptop model got 79 of 100 right on my mailbox, but only 40 of 60 on Enron work emails. It is weakest at personal messages and job applications. After I labeled 470 conversations by hand, it is about 84% (an estimate).
- The program's messages are in Chinese. The setup guide explains the common ones.
- If an email has many links to one website, the ones shown may not be the right ones.
- Emails in the local database are not encrypted.
- It runs on my laptop. It is not deployed to a server.

## License

[MIT](LICENSE)
