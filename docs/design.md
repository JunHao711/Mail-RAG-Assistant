# Design and decisions

## Before I ask

Sync → clean → cut into chunks → embedding → store in Postgres with pgvector.

- **Clean** removes signatures and quoted replies. A quoted reply is kept for search only when no other email in the mailbox has it.
- **Embedding** turns text into numbers, so the code can search by meaning. It runs on my laptop.
- **pgvector** fits because Postgres can keep both normal data and vector data.

## When I ask

![How one question is answered](images/how-it-works.png)

1. **Hybrid search** finds up to 40 emails, by keyword and by meaning. Keyword search helps with exact words, like a car plate number.
2. **Reranking:** an LLM reads two short parts of each email and picks the best 5.
3. **Malicious email check:** emails that try to control the AI are removed. The picture leaves this step out.
4. **Answer:** an LLM reads the emails that are left. It returns the answer and the email numbers.
5. **Sources:** the code uses the numbers to get the sender, date and subject from the database. The AI cannot make up a source, but its answer can still be wrong.
6. **Links:** the code shows a link only if it is in the source email. It writes the link as `hxxps://shop[.]example`, so nobody can click it by accident.
7. If there is no valid source, the result is "not found".

## Decision 1: which model reads which email

![Which model reads which email](images/which-model.png)

- **Fake emails** use `gpt-6-luna` through OpenRouter.
- **Real emails** use `gpt-oss:20b` on my laptop.
- **Why:** my real emails may contain sensitive info.
- **How it is blocked:** fake emails have their own database, and every ID starts with `demo-`. The code checks the whole database before every request to OpenRouter. This is in the code, not in the prompt, and there is a test for it.
- **Limit:** the check looks at IDs, not at the content.
- **Trade-off:** I keep my privacy, but the laptop model is slower and easier to trick.

## Decision 2: reranking is on

- **Why:** in my first test, the right email was found but ranked too low.
- **Result:** 25/30 without it, 28/30 with it. My target was 27.
- **Trade-off:** it adds about 10 seconds per question, sometimes about 30.
- **Not proven:** I wanted 5 more correct questions to call it clearly better. It gained 3.

I added reranking before the final test and wrote down the reason for keeping it afterwards.

## Decision 3: the agent is off by default

![Plain RAG and agent](images/rag-and-agent.png)

- **Plain RAG:** the code searches once, and the AI reads 5 emails.
- **Agent:** the AI chooses which tool to use next, up to 6 steps.
- **Why it helps:** a total may need 6 bills, but plain RAG only reads 5 emails. The agent can list all of them and add the numbers.
- **Why it is off:** most questions only need one email. On 30 mixed questions, the agent cost about 4 times as much and got 1 more correct.
- **Limit:** it works on fake emails only. With the laptop model it got 6 or 7 of 10 questions right, below my target of 8. It often stopped after one search.

## Safety

- **An email can try to give orders to the AI.** This is called prompt injection.
- **Two checks look for it.** First, fixed rules (regex) catch known phrases. Second, the laptop model reads the email and must copy the exact sentence that tries to control the answer. The code checks that the sentence is really in the email, because the model sometimes makes things up.
- **When it runs:** on new emails from the last 14 days, and on older emails when a question finds them.
- **False alarms:** 2 of 547 real emails were blocked by mistake.
- **The AI has no tool to send, delete or change emails.** The agent can only search, list, read and add numbers.
- **The Gmail code can only read emails and change `AI/` labels.** It refuses everything else.
- **Emails about passwords or codes are hidden from the AI.** Keywords in the subject and sender decide this, so some may be missed.
- **What is not solved:** the check can miss an email, so the AI can still believe it and give a wrong answer. A normal scam that does not try to control the AI is not blocked. That is why every answer shows its sources.

## Not deployed yet

I planned to run it on my own server, but the server has 4 GB of memory. The model uses about 16 GB on my laptop. Using OpenRouter for real emails would break my privacy plan.
