"""Bugs found going through all of dev (Ben, 27 Dec: "DEBUG ALL OF DEV")."""

import json
from datetime import timedelta

import pytest
from django.core.cache import cache
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from agent import conversation
from agent.llm import LLMError, LLMUnavailable, ScriptedLLM
from alerts import core
from journal import export, queue
from journal.models import Clarification, Conversation, Job, Rule
from journal.worker import process_one
from trackers.goals import services as goals
from trackers.goals.models import Goal
from trackers.water.models import Drink

pytestmark = pytest.mark.django_db


def ask(enqueue):
    job = Job.objects.create(
        entry=enqueue("bench"), kind=Job.Kind.TASK, status=Job.Status.NEEDS_INPUT
    )
    return Clarification.objects.create(job=job, question="How heavy?", tool_call_id="c1")


def told(response) -> dict:
    assert response.status_code == 204
    return json.loads(response["HX-Trigger"])


# --- answers given in place ---------------------------------------------------


def test_an_answer_that_cant_be_taken_says_why_where_it_was_given(logged_in, enqueue):
    q = ask(enqueue)
    url = reverse("answer_question", args=[q.pk])
    sent = told(logged_in.post(url, {"text": " "}, HTTP_HX_REQUEST="true"))
    assert sent["answer-refused"]["text"] and "questions-changed" not in sent
    # nothing is left over for the next page to show as well
    assert 'class="message' not in logged_in.get(reverse("dashboard")).content.decode()


@pytest.mark.parametrize("name", ["answer_question", "dismiss_question"])
def test_a_question_answered_elsewhere_is_shown_again_as_it_stands(logged_in, enqueue, name):
    q = ask(enqueue)
    queue.answer(q, "60 kg")
    sent = told(logged_in.post(reverse(name, args=[q.pk]), {"text": "70"}, HTTP_HX_REQUEST="true"))
    assert sent == {"questions-changed": {"count": 0}}
    q.refresh_from_db()
    assert q.answer == "60 kg"


def test_a_rule_in_no_words_says_why(logged_in):
    rule = Rule.objects.create(text="Milk is semi-skimmed", source="brigit", state="suggested")
    url = reverse("rule_decide", args=[rule.pk])
    sent = told(logged_in.post(url, {"text": ""}, HTTP_HX_REQUEST="true"))
    assert "Say yes or no" in sent["answer-refused"]["text"]
    logged_in.post(url, {"answer": "yes"}, HTTP_HX_REQUEST="true")
    sent = told(logged_in.post(url, {"text": ""}, HTTP_HX_REQUEST="true"))
    assert "questions-changed" in sent


# --- rules brigit suggests ----------------------------------------------------


def test_every_suggested_rule_loses_its_prefix(db):
    reply = (
        "SUMMARY: Soup.\nSUGGEST: Milk is semi-skimmed | Said twice.\n"
        "SUGGEST: Tea has no sugar | Said so.\n- **SUGGEST:** Eggs are large | Always."
    )
    _, lines = conversation._split_off_rules(reply)
    assert conversation._suggest(Conversation(), lines) == 3
    assert set(Rule.objects.values_list("text", flat=True)) == {
        "Milk is semi-skimmed",
        "Tea has no sugar",
        "Eggs are large",
    }


# --- "brigit unreachable" -----------------------------------------------------


def test_an_outage_lasts_until_brigit_answers(enqueue, settings):
    settings.LLM_CONVERSATION = True
    core.llm_failed(timezone.now() - timedelta(minutes=20))
    began = cache.get(core.LLM_DOWN_KEY)
    enqueue("a banana")
    assert process_one(ScriptedLLM([]))  # the first step doesn't ask brigit anything
    assert cache.get(core.LLM_DOWN_KEY) == began
    assert process_one(ScriptedLLM([LLMUnavailable("down")]))
    assert cache.get(core.LLM_DOWN_KEY) == began


def test_any_answer_from_brigit_ends_the_outage(enqueue):
    core.llm_failed(timezone.now())
    enqueue("a banana")
    process_one(ScriptedLLM([LLMError("nonsense")] * 5))
    assert cache.get(core.LLM_DOWN_KEY) is None


# --- pages --------------------------------------------------------------------


@pytest.mark.parametrize("month", ["0001-01", "9999-12", "1900-01", "2999-12", "nope"])
def test_a_month_out_of_range_still_opens_the_calendar(logged_in, month):
    assert logged_in.get(reverse("calendar:agenda"), {"month": month}).status_code == 200


def test_food_search_ignores_what_postgresql_refuses(logged_in):
    assert logged_in.get("/meals/foods/search/", {"q": "\x00"}).status_code == 200


def test_a_goal_since_the_start_comes_first(db):
    Goal.objects.create(metric="steps", target=9000, starts_on=timezone.localdate())
    Goal.objects.create(
        metric="steps", target=8000, ends_on=timezone.localdate() - timedelta(days=1)
    )
    assert [g.target for g in goals.history("steps")] == [8000, 9000]


# --- many entries at once -----------------------------------------------------


def test_the_log_asks_about_all_entries_at_once(enqueue):
    def queries(n):
        for _ in range(n):
            entry = enqueue("a glass of water")
            Drink.objects.create(ml=250, drunk_at=timezone.now(), source_entry=entry)
        with CaptureQueriesContext(
            connection,
        ) as seen:
            text = export.build(1)
        assert text.count("Saved in Water") == n + (0 if n == 2 else 2)
        return len(seen)

    few = queries(2)
    assert queries(8) - few <= 8  # one each for the drinks, none for the other trackers


def test_records_are_the_same_asked_together_or_alone(enqueue):
    with_drink, without = enqueue("a glass of water"), enqueue("hello")
    Drink.objects.create(ml=250, drunk_at=timezone.now(), source_entry=with_drink)
    saved = queue.saved_in([with_drink, without])
    assert saved == {with_drink.pk: {"water"}, without.pk: set()}
    for entry in (with_drink, without):
        assert queue.entry_records(entry, saved) == queue.entry_records(entry)
