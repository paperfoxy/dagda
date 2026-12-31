"""The 12 places where brigit's words and its tools disagreed (prompt check, 27 Dec)."""

import json
from datetime import datetime

import pytest
from django.utils import timezone

from agent import conversation, prompts, runner, whole
from agent.amounts import gave_numbers
from agent.contract import ToolContext
from agent.llm import AssistantMessage, ScriptedLLM, ToolCall
from agent.registry import registry
from agent.runner import AskAboutArgs, ask_user_spec
from agent.schema import compact_schema
from journal import queue
from journal.models import Clarification, Entry, Job
from trackers.calendar.models import Event
from trackers.goals.models import Goal, RestDay
from trackers.sleep.models import Night
from trackers.weight.models import WeighIn

pytestmark = pytest.mark.django_db
TUESDAY = "2026-12-15 13:00"


def context(text, at=TUESDAY):
    when = timezone.make_aware(datetime.strptime(at, "%Y-%m-%d %H:%M"))
    entry = Entry.objects.create(text=text)
    Entry.objects.filter(pk=entry.pk).update(created_at=when)
    entry.refresh_from_db()
    slugs = [t.slug for t in registry.enabled()]
    job = Job.objects.create(entry=entry, kind=Job.Kind.TASK, mode="change", trackers=slugs)
    return ToolContext(now=when, entry=entry, job=job)


def run(text, tool, at=TUESDAY, **args):
    ctx = context(text, at)
    return runner._run_tool(ctx.job, ctx, tool, json.dumps(args))


@pytest.mark.parametrize(
    "text, goal, target",
    [
        ("aim for 12k steps", "steps", 12000),
        ("aim for 12,000 steps", "steps", 12000),
        ("3 litres of water a day", "water", 3000),
        ("aim for three and a half litres of water", "water", 3500),
        ("get to 12 stone by 1 april", "weight", 76.2),
        ("get to 12 stone 4 by 1 april", "weight", 78),
        ("get to 170 lbs by 1 april", "weight", 77.1),
    ],
)
def test_a_goal_in_other_units_is_theirs(text, goal, target):
    WeighIn.objects.create(measured_at=timezone.make_aware(datetime(2026, 12, 15, 9)), weight_kg=82)
    by = {"by_date": "1 April"} if goal == "weight" else {}
    result = run(text, "set_goal", goal=goal, target=target, **by)
    assert result.ok, result.message
    assert Goal.objects.get(metric=goal, source_entry__text=text).target == pytest.approx(target)


@pytest.mark.parametrize(
    "text, goal, target",
    [
        ("lose 4 kg by 1 april", "weight", 76),
        ("walk more, aim for 10 km a week", "steps", 10000),
        ("drink more water", "water", 3000),
    ],
)
def test_a_goal_brigit_worked_out_is_still_refused(text, goal, target):
    by = {"by_date": "1 April"} if goal == "weight" else {}
    result = run(text, "set_goal", goal=goal, target=target, **by)
    assert not result.ok and "ask_user" in result.message


@pytest.mark.parametrize(
    "text, amount, unit, ml",
    [
        ("pint of water", 568, "ml", 568),
        ("pint of water", 1, "pint", 568),
        ("half a litre of water", 500, "ml", 500),
        ("two 500ml bottles of water", 1000, "ml", 1000),
        ("can of sparkling water", 330, "ml", 330),
    ],
)
def test_a_measure_of_water_is_an_amount(text, amount, unit, ml):
    result = run(text, "log_drink", amount=amount, unit=unit)
    assert result.ok and f"{ml} ml" in result.message


@pytest.mark.parametrize("text", ["had some water", "big bottle of water", "500ml of water"])
def test_water_nobody_measured_is_still_refused(text):
    assert not run(text, "log_drink", amount=750, unit="ml").ok


@pytest.mark.parametrize(
    "text, given",
    [
        ("pint of cider", True),
        ("tablespoon of honey", True),
        ("can of cola", True),
        ("bowl of pasta", False),
        ("some cola", False),
    ],
)
def test_a_measure_of_food_is_an_amount(text, given):
    assert gave_numbers(context(text)) is given


@pytest.mark.parametrize(
    "text, at, date, woke, day",
    [
        ("just woke up, slept from 10pm", "2026-12-15 02:00", "today", "02:00", 15),
        ("just woke up, slept from 10pm", "2026-12-15 02:00", "2026-12-15", "02:00", 15),
        ("napped 10pm to 11.30pm", "2026-12-15 00:45", "today", "23:30", 14),
        ("slept 10pm to 7am", "2026-12-15 01:00", "today", "07:00", 14),
        ("slept 10pm to 2am", "2026-12-15 08:00", "today", "02:00", 15),
    ],
)
def test_sleep_goes_by_the_date_they_woke(text, at, date, woke, day):
    result = run(text, "log_night", at=at, date=date, woke_time=woke, asleep_time="22:00")
    assert result.ok, result.message
    night = timezone.localtime(Night.objects.get().woke_at)
    assert (night.day, f"{night:%H:%M}") == (day, woke)


def test_stock_says_that_meals_take_food_out():
    assert "comes out of stock by itself" in registry.get("stock").guidance_for("change")


def ask(ctx, **question):
    call = ToolCall(id="q", name="ask_user", arguments=json.dumps({"questions": [question]}))
    runner._ask_user(ctx.job, call, prompts.NOTHING_TO_LOG)
    return Clarification.objects.order_by("-id").first().choices[-1]


def test_a_question_that_names_no_tracker_never_offers_gym_an_estimate(settings):
    settings.LLM_SECOND_LOOK = False
    ctx = context("did bench")
    assert ask(ctx, question="What did you do?") == "Nothing to log"
    runner._run_tool(ctx.job, ctx, "find_workouts", "{}")
    assert ask(ctx, question="How many sets and reps?") == "Leave it blank"
    assert ask(ctx, question="How much soup?", tracker="meals") == "Use your best estimate"
    one = ask_user_spec(AskAboutArgs)["function"]["parameters"]["$defs"]["AskOneArgs"]
    assert "tracker" in one["required"]


def test_giving_an_all_day_event_times_never_adds_another():
    added = run("mum here friday all day", "add_event", title="Mum", date="friday", all_day=True)
    result = run(
        "mum isn't here all day", "update_event", event_id=added.data["event_id"], all_day=False
    )
    assert not result.ok and "leave the event as it is" in result.message
    assert "add_event" not in result.message and Event.objects.count() == 1


def test_a_chat_is_not_a_failed_log(settings):
    settings.LLM_CONVERSATION = True
    entry = queue.enqueue_entry("cheers brigit")
    replies = [AssistantMessage(content=text) for text in ("You're welcome!", "ANSWERED")]
    client = ScriptedLLM(replies)
    for _step in range(2):
        runner.run_job(entry.jobs.get(status=Job.Status.QUEUED), client)
    assert entry.jobs.get(kind="task").status == Job.Status.DONE
    assert "thanks or a chat" in client.calls[-1]["messages"][-1]["content"]


@pytest.mark.parametrize("slug", ["weight", "sleep", "steps", "goals"])
def test_leave_it_blank_means_one_thing(slug):
    rules = whole.tracker_rules(registry.get(slug), conversation._stand_in())
    assert "save without that number" not in rules and "log nothing for it" in rules


def test_days_off_are_sent_to_one_tool():
    end_date = compact_schema(
        next(t.args for t in registry.get("calendar").tools() if t.name == "add_event")
    )["properties"]["end_date"]["description"]
    assert "set_holiday" in end_date and "(a holiday)" not in end_date


@pytest.mark.parametrize("words, day", [("tomorrow", 16), ("monday", 14), ("the 18th", 18)])
def test_a_rest_day_can_be_past_or_to_come(words, day):
    assert run(f"{words} is a rest day", "rest_day", date=words).ok
    assert RestDay.objects.get().day.day == day


@pytest.mark.parametrize("text, ok", [("per 100: 250 kcal", True), ("portion: 250 kcal", False)])
def test_a_label_per_100_needs_no_unit(text, ok):
    nutrition = {"basis": "100g", "kcal": 250, "protein_g": 1, "carbs_g": 1, "fat_g": 1}
    assert run(text, "save_food", name="Soup", from_person=True, nutrition=nutrition).ok is ok


def test_nothing_written_for_us_reaches_brigit():
    system, tools = conversation._fixed(conversation._stand_in())
    sent = system + json.dumps(tools, ensure_ascii=False)
    assert "(Ben" not in sent and "Qwen" not in sent and "pauses" not in sent
    assert "\nSo for" not in system and "Their days run 05:00 to 05:00. So for" in system


def test_midnight_is_a_time_they_gave():
    text = "slept midnight till half 9"
    result = run(
        text, "log_night", "2026-12-15 09:44", woke_time="09:30", asleep_time="00:00", date="today"
    )
    assert result.ok, result.message
    assert timezone.localtime(Night.objects.get().asleep_at).strftime("%d %H:%M") == "15 00:00"


def test_midnight_covers_only_one_of_the_times():
    result = run(
        "asleep by midnight", "log_night", woke_time="08:00", asleep_time="00:00", date="today"
    )
    assert not result.ok and "woke_time" in result.message
