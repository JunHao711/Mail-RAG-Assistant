"""v2 阶段 1：清理正文。"""
import pytest

from mailpilot.clean import clean, fill, paragraphs, quoted


@pytest.mark.parametrize("body", [
    "Yes, 3pm works.\n\nOn Mon, 1 Dec 2026 at 10:00, Amy <amy@example.com> wrote:\n> Can we meet?\n> Amy",
    "Yes, 3pm works.\n\nOn Mon, 1 Dec 2026 at 10:00, Amy\n<amy@example.com> wrote:\nCan we meet?",
    "Yes, 3pm works.\n\nAmy <amy@example.com> 于2026年12月1日周二 10:00写道：\n> 可以见面吗",
    "Yes, 3pm works.\n\nPada Isn, 1 Dis 2026, Amy <amy@example.com> menulis:\n> Boleh jumpa?",
    "Yes, 3pm works.\n-----Original Message-----\nFrom: Amy\nCan we meet?",
    "Yes, 3pm works.\n\nFrom: Amy\nSent: Monday\nTo: Me\nSubject: Meet\n\nCan we meet?",
    "Yes, 3pm works.\n-- \nBob Tan\n012-000 0000",
    "Yes, 3pm works.\n\nSent from my iPhone",
])
def test_quotes_and_signature_removed(body):
    assert clean(body) == "Yes, 3pm works."


def test_reply_below_quote_is_kept():
    body = "On Mon, 1 Dec 2026, Amy <a@example.com> wrote:\n> Can we meet?\n\nYes, 3pm."
    assert clean(body) == "Yes, 3pm."


def test_reply_directly_above_chinese_attribution_and_narrative_kept():
    assert clean("好的\nAmy 于2026年12月1日写道：\n> 可以吗") == "好的"
    assert clean("他写道：\n今天很好") == "他写道：\n今天很好"


def test_forwarded_content_is_kept():
    body = "FYI\n\nFrom: Bank\nSent: Monday\nSubject: Bill\n\nRM100 due"
    assert "RM100 due" in clean(body, "Fwd: Bill")
    assert "RM100 due" not in clean(body, "Re: Bill")


def test_long_text_after_dashes_is_not_a_signature():
    body = "Intro\n--\n" + "\n".join(f"Item {i}" for i in range(20))
    assert "Item 19" in clean(body)
    assert "word" in clean("Intro\n--\n" + "word " * 100)  # 行数少但很长


def test_urls_shortened_without_eating_chinese_and_invisible_removed():
    assert clean("看这里https://a.example.com/x?y=1&z=2。谢谢\u200b\u034f") == "看这里a.example.com。谢谢"


def test_never_empties_a_non_empty_mail():
    assert clean("> only quoted") == "> only quoted"


def test_fill_only_touches_uncleaned(conn):
    for i, done in (("a", None), ("b", "KEEP")):
        conn.execute(
            """INSERT INTO emails (gmail_id, thread_id, sender, recipients, subject, date, body_text,
               labels, is_read, is_sent, is_sensitive, body_clean)
               VALUES (%s, 't', '', '', '', now(), 'hi', '{}', true, false, false, %s)""", [i, done])
    assert fill(conn) == 1
    assert conn.execute("SELECT body_clean FROM emails ORDER BY gmail_id").fetchall() == [("hi",), ("KEEP",)]


ALI = "On Mon, 1 Dec 2026, Ali <ali@example.com> wrote:\n> The meeting moved to Friday\n> at 3pm.\n>\n> See you in Cyberjaya."


def test_quoted_text_is_kept_only_when_the_inbox_does_not_have_it():
    assert quoted("No problem.\n\n" + ALI, "Re: Meeting", set()) == (
        "On Mon, 1 Dec 2026, Ali <ali@example.com> wrote:\nThe meeting moved to Friday\nat 3pm.\n\nSee you in Cyberjaya.")
    known = {flat for _, flat in paragraphs("The meeting moved to Friday at 3pm.\n\nSee you in Cyberjaya.")}
    assert quoted("No problem.\n\n" + ALI, "Re: Meeting", known) == ""  # 原信在 inbox，换行不同也认得


def test_same_quote_is_kept_once_and_headers_are_not_kept_alone():
    known, outlook = set(), "Ok.\n-----Original Message-----\nFrom: Ali\nSent: Monday\nTo: Siti\nSubject: Meet\n\nFriday 3pm."
    first = quoted(outlook, "RE: Meet", known)
    assert "From: Ali" in first and "Friday 3pm." in first and "Ok." not in first
    assert quoted(outlook.replace("Ok.", "Thanks!"), "RE: Meet", known) == ""
    assert quoted("Just a normal mail.", "Hi", set()) == ""
