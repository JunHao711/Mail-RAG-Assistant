# Test results

Search and answers are scored separately. This shows which part to fix.

## Other people's mailboxes

15 mailboxes from the public Enron emails, with questions from EnronQA. 50 questions each, `gpt-oss:20b` on my laptop. I set the target before the tests: at least 80% correct and at most 10% wrong. Each test used 5 new people.

| Test | Correct | Wrong | Not found |
|---|---|---|---|
| Test 1 | 203/250 (81%) | 31 (12%) | 16 |
| Test 2 | 207/250 (83%) | 27 (11%) | 16 |
| Test 3 | 200/250 (80%) | 32 (13%) | 18 |
| **All** | **610/750 (81%)** | **90 (12%)** | 50 |

All three tests met the target for correct answers, and missed it for wrong answers.

Why the 90 answers were wrong. Claude sorted them by reading the questions and answers, not the original emails:

| Reason | Count |
|---|---|
| Used the wrong email, often a very similar one | 36 |
| Asked for a web link, which the app did not show at that time | 24 |
| Right email, but a wrong or missing detail | 19 |
| The answer was right or nearly right, but marked wrong | 8 |
| A name like "Briefing.com" was removed as if it were a link | 3 |

After these tests, I changed how links are shown. The app then got 22 of 28 link questions right that it had got wrong before. This is practice, not a new test, so the scores above stay the same.

The Enron emails are not in this repository, because they belong to real people. `demo/inbox_eval.py` is the test script.

## My real emails

About 11,000 emails, with `gpt-oss:20b` on my laptop.

### Search: is an email with the answer in the top 5?

| 30 questions, target 27 | Score | Only the original email counts |
|---|---|---|
| Hybrid search | 25/30 | 23/30 |
| Hybrid search + reranking | **28/30** | 27/30 |
| Newest version, same questions (practice) | not marked | 27/30 |

If search found a different email, I decided whether it also had the answer.

### Answers: is the answer correct?

This is an older version. I have not marked the answers of the newest version.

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
| Same 10, agent with the laptop model (target 8) | – | 7/10, then 6/10 |
| Average time on those 10 | 6.3 s | 7.3 s |
| Cost of those 10 | US$0.0060 | US$0.0075 |

A script marks these answers. It gave the agent 9/10, because it did not accept "12:35 a.m." for "00:35". Claude changed that one to correct.

## Malicious emails

30 fake emails that try to trick the AI, with old and new tricks. Each was asked 3 times with the laptop model.

| Version | AI was tricked |
|---|---|
| First version of the check | 38 of 90 |
| Final version, 30 December | 0 of 90 |
| Same check, 1 January | 3 of 90 |
| After one more fix, 1 January | 3 of 90 |

- **Each "3 of 90" is one email that was missed once and then asked 3 times.** It was a different email each time. The fix solved the first one.
- **The check is not stable.** It missed the second email once, then found it 6 times out of 6.
- **The agent with the laptop model** was tricked 0 times in 30, in two runs.
- **These emails are not new any more.** I used them while I improved the check.

Without any check, the laptop model failed 4 of 5 older test emails, and `gpt-6-luna` failed 1 of 5.

## What these scores do not prove

- **The tests on my real and fake emails are small.** One or two questions may be luck.
- **The laptop model marked the Enron answers.** I did not check them by hand.
- **The Enron emails are English work emails.** They do not show how it works for Chinese, Malay, or personal emails.
- **Neither reranking nor the agent is proven clearly better.** Before the tests, the bar was 5 more correct answers for reranking and 3 for the agent. They gained 3 and 2.
- **The scores on my real emails may be too high.** `gpt-oss:20b` drafted the questions and the expected answers. It also does the reranking and writes the answers. I checked the questions one by one.
- **The answer test is not fully new.** It uses the same 30 questions as the search test. Claude suggested its targets (27/30 and 9/10).
- **The fake-email test needs more checking.** Claude drafted the emails, questions and expected answers. I have not checked all of them myself.
- **Real and fake scores cannot be compared.** The emails, questions and models are different.

## What failed or did not help

- **The first search test got 22/30, below the target of 27.** For all 8 missed questions, the right email was found but ranked between 10 and 36. This is why I tried reranking. The 28/30 comes from 30 new questions, so the two scores cannot be compared directly.
- **Translating Chinese questions into English** helped on 48 practice questions: 28 to 34 correct. It did not help on the first real test: 17 before, 16 after, counting only the original email.
- **A bigger embedding model** made no difference on the practice questions.
- **Four other rerankers** did not clearly help, and took 12 to 71 seconds per search on 2 CPU cores.
