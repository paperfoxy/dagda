"""The chat above the log bar (Ben, 27 Dec): the entries as one conversation."""

from datetime import timedelta

import pytest
from django.urls import reverse
from django.utils import timezone

from journal import chat, queue
from journal.models import Clarification, Entry, Job, Upkeep

pytestmark = pytest.mark.django_db

NOW = timezone.now()


def _at(minutes_ago):
    return NOW - timedelta(minutes=minutes_ago)


def _said(text, ago, *, done=None, result="", status="done", error="", source="web"):
    entry = Entry.objects.create(text=text, source=source)
    Entry.objects.filter(pk=entry.pk).update(created_at=_at(ago))
    entry.refresh_from_db()
    job = Job.objects.create(
        entry=entry,
        kind="task",
        trackers=["meals"],
        status=status,
        result=result,
        error=error,
        finished_at=_at(done) if done is not None else None,
    )
    return entry, job


def _asked(job, question, ago, *, answer="", answered=None, status=None, choices=()):
    q = Clarification.objects.create(
        job=job,
        question=question,
        choices=list(choices),
        tool_call_id="c1",
        status=status or ("answered" if answer else "open"),
        answer=answer,
        answered_at=_at(answered) if answered is not None else None,
    )
    Clarification.objects.filter(pk=q.pk).update(created_at=_at(ago))
    return q


def _kinds(lines):
    return [(line.kind, line.text) for line in lines]


def test_message_question_answer_and_reply_in_the_order_they_were_said():
    _, job = _said("pasta for lunch", 30, done=20, result="Logged lunch.")
    _asked(job, "How much?", 28, answer="Half", answered=25)
    lines, more = chat.lines()
    assert _kinds(lines) == [
        ("you", "pasta for lunch"),
        ("question", "How much?"),
        ("answer", "Half"),
        ("reply", "Logged lunch."),
    ]
    assert [line.mine for line in lines] == [True, False, True, False]
    assert not more
    assert not any(line.about for line in lines)


def test_a_reply_says_what_it_is_about_when_something_came_in_between():
    _said("pasta", 30, done=10, result="Logged pasta.")
    _said("a run", 20, done=15, result="Logged a run.")
    lines, _ = chat.lines()
    assert [(line.text, line.about) for line in lines] == [
        ("pasta", ""),
        ("a run", ""),
        ("Logged a run.", ""),
        ("Logged pasta.", "pasta"),
    ]


@pytest.mark.parametrize(
    ("status", "kind"), [("queued", "waiting"), ("running", "busy"), ("failed", "failed")]
)
def test_where_a_message_is_up_to(status, kind):
    _said("pasta", 5, status=status, error="No tool worked." if status == "failed" else "")
    lines, _ = chat.lines()
    assert [line.kind for line in lines] == ["you", kind]


def test_nothing_added_and_undone_are_said():
    _said("hello", 30, done=29)
    undone, _ = _said("pasta", 20, done=19, result="Logged pasta.")
    Entry.objects.filter(pk=undone.pk).update(undone_at=_at(5))
    lines, _ = chat.lines()
    assert ("reply", "Nothing was added.") in _kinds(lines)
    assert _kinds(lines)[-1] == ("note", "Undone")


def test_brigits_own_work_shows():
    _said("pasta", 60, done=59, result="Logged.")
    Upkeep.objects.create(kind="condense", state="done", started_at=_at(30))
    Upkeep.objects.create(kind="condense", state="done", started_at=_at(600))  # before it all
    Upkeep.objects.create(kind="prime", state="running", started_at=_at(1))
    assert _kinds(chat.lines()[0])[2:] == [
        ("note", "brigit condensed your conversation"),
        ("busy", "brigit is priming"),
    ]


def test_only_what_was_typed_is_in_it():
    _said("Weight machines", 5, source="watch")
    assert chat.lines()[0] == []


def test_goes_back_a_page_at_a_time(logged_in):
    for n in range(chat.SHOWN + 3):
        _said(f"message {n:02d}", 500 - n, done=499 - n, result="ok")
    page = logged_in.get(reverse("chat")).content.decode()
    assert "message 02" not in page and "message 03" in page
    assert f'data-chat-earlier="{chat.SHOWN * 2}"' in page
    page = logged_in.get(reverse("chat"), {"n": chat.SHOWN * 2}).content.decode()
    assert "message 00" in page and "data-chat-earlier" not in page
    assert logged_in.get(reverse("chat"), {"n": "²"}).status_code == 200


def test_open_question_is_answered_from_the_chat(logged_in):
    _, job = _said("stir fry", 5, status="needs_input")
    q = _asked(job, "How much?", 4, choices=["Half the pan"])
    page = logged_in.get(reverse("chat")).content.decode()
    url = reverse("answer_question", args=[q.pk])
    assert f'hx-post="{url}"' in page and 'value="Half the pan"' in page
    logged_in.post(url, {"answer": "Half the pan"}, HTTP_HX_REQUEST="true")
    page = logged_in.get(reverse("chat")).content.decode()
    assert f'hx-post="{url}"' not in page
    assert '<p class="ch-text">Half the pan</p>' in page


def test_names_and_escaping(logged_in):
    _said("<b>pasta</b>", 5, done=4, result="<i>Logged</i>")
    page = logged_in.get(reverse("chat")).content.decode()
    assert '<span class="ch-who">usr</span>' in page and '<span class="ch-who">sys</span>' in page
    assert "<b>pasta" not in page and "<i>Logged" not in page


def test_the_pages_carry_the_chat_key_but_not_its_lines(logged_in):
    queue.enqueue_entry("two eggs please")
    page = logged_in.get(reverse("settings")).content.decode()
    assert "data-chat-toggle" in page and f'data-chat-url="{reverse("chat")}"' in page
    assert 'class="ch-row' not in page


def test_logged_out_cannot_read_it(client):
    assert client.get(reverse("chat")).status_code == 302
