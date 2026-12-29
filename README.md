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
- **Add Gmail labels** automatically, and learn when I correct one.
- **Use an agent** for questions that need many emails, like a total. It works on fake emails only.

## How it works

![How one question is answered](docs/images/how-it-works.png)

| Emails | Model |
|---|---|
| Fake | `gpt-6-luna`, through OpenRouter |
| Real | `gpt-oss:20b`, on my laptop |

Before every request to OpenRouter, the code checks the whole database. If one email is not fake, it blocks the request.

More: [design and decisions](docs/design.md).

## Folder structure

```
Mail-RAG-Assistant/
├── mailpilot/       main program
├── tests/           automated tests
├── demo/            fake emails and test questions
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
| Choose the AI model | `llm.py`, `ollama.py` |
| Tests of search and answers | `eval_set.py` (real emails), `demo_eval.py` and `demo.py` (fake emails) |
| Other | `config.py`, `db.py`, `schema.sql`, `log.py`, `report.py`, `telegram.py` |

## Results

| Test | Score |
|---|---|
| Real emails: is the right email in the top 5? | 28/30 |
| Real emails: is the answer correct? | 28/30 |
| Real emails: says "not found" when there is no answer | 10/10 |
| Fake emails: is the answer correct? (first run) | 29/30 |

- **These are small tests, and the scores may be too high.** The two 28/30 scores use the same 30 questions.
- **Search is the weak part.** Both wrong answers on real emails happened because search did not find the right email.
- **The AI can still be tricked.** The laptop model failed 4 of 5 malicious test emails. Check the original email before you pay anything.

More: [all scores and limits](docs/eval.md).

## Try it with fake emails

You do not need a Gmail account. You need [uv](https://docs.astral.sh/uv/), Docker, and an OpenRouter API key.

1. Install:

   ```
   uv sync
   cp .env.example .env
   ```

2. Open `.env`. Set `POSTGRES_PASSWORD` to any password, and `OPENROUTER_API_KEY` to your key.

3. Start the database and load the 105 fake emails. The first run also downloads the embedding model.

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

No API key? Install Ollama with `gpt-oss:20b` and leave the key empty. The agent will not work.

## Run the tests

```
uv run pytest
```

The tests use fake emails and a fake model. The database must be running.

## Known limits

- It cannot read scanned PDFs, Word or Excel files.
- Emails in the local database are not encrypted.
- Labels are about 84% correct. This is an estimate.
- It runs on my laptop. It is not deployed to a server.

To use it with a real mailbox, see the [setup guide](docs/guide.zh.md) (Chinese).
