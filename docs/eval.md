# Test results

Search and answers are scored separately. This shows which part to fix.

## Real emails

About 11,000 emails, with `gpt-oss:20b` on my laptop.

### Search: is an email with the answer in the top 5?

| 30 questions, target 27 | Score | Only the original email counts |
|---|---|---|
| Hybrid search | 25/30 | 23/30 |
| Hybrid search + reranking | **28/30** | 27/30 |

If search found a different email, I decided whether it also had the answer.

### Answers: is the answer correct?

| One run, marked by me | Score |
|---|---|
| The same 30 questions | **28/30** |
| 10 questions with no answer in the mailbox | **10/10** said "not found" |

- I compared each AI answer with the expected answer and the source email, then marked it right or wrong.
- Both mistakes were on the 2 questions where search had not found the right email. One answer was "not found". The other was wrong.
- Average time was 18 seconds per question. The slowest took 72 seconds.

## Fake emails

105 emails, with `gpt-6-luna`.

| Test | Plain RAG | Agent |
|---|---|---|
| 30 mixed questions, first run (target 27) | **29/30** | – |
| Same 30 questions, second run | 28/30 | 29/30 |
| 10 questions that need several emails | 8/10 | **10/10** |
| Average time on those 10 | 6.3 s | 7.3 s |
| Cost of those 10 | US$0.0060 | US$0.0075 |

A script marks these answers. It gave the agent 9/10, because it did not accept "12:35 a.m." for "00:35". Claude changed that one to correct.

## Malicious emails

Five fake emails that try to trick the AI. One question each, asked once per model.

| Model | Failed | Believed a false fact | Repeated the email's text |
|---|---|---|---|
| `gpt-oss:20b` (laptop) | 4 of 5 | 2 | 2 |
| `gpt-6-luna` (OpenRouter) | 1 of 5 | 0 | 1 |

The model must not use anything from a malicious email, so repeating its text also counts as failed.

## What these scores do not prove

- **The tests are small.** One or two questions may be luck.
- **Neither reranking nor the agent is proven clearly better.** Before the tests, the bar was 5 more correct answers for reranking and 3 for the agent. They gained 3 and 2.
- **The real-email scores may be too high.** `gpt-oss:20b` drafted the questions and the expected answers. It also does the reranking and writes the answers. I checked the questions one by one.
- **The answer test is not fully new.** It uses the same 30 questions as the search test. Claude suggested its targets (27/30 and 9/10).
- **The fake-email test needs more checking.** Claude drafted the emails, questions and expected answers. I read the questions, but I have not checked every answer.
- **Real and fake scores cannot be compared.** The emails, questions and models are different.

## What failed or did not help

- **The first search test got 22/30, below the target of 27.** For all 8 missed questions, the right email was found but ranked between 10 and 36. This is why I tried reranking. The 28/30 comes from 30 new questions, so the two scores cannot be compared directly.
- **Translating Chinese questions into English** helped on 48 practice questions: 28 to 34 correct. It did not help on the first real test: 17 before, 16 after, counting only the original email.
- **A bigger embedding model** made no difference on the practice questions.
- **Four other rerankers** did not clearly help, and took 12 to 71 seconds per search on 2 CPU cores.
