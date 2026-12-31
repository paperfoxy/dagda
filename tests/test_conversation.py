"""One running conversation with brigit, condensed when nearly full (agent.conversation)."""

import json
import threading
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
from django.core.cache import cache
from django.utils import timezone

from agent import conversation, prompts
from agent.llm import (
    AssistantMessage,
    Cancelled,
    LlamaCppClient,
    LLMError,
    LLMUnavailable,
    ScriptedLLM,
)
from dagda import days
from journal import queue, replay
from journal.models import Clarification, Conversation, Entry, Job, LLMCallLog, Memory, Upkeep
from tests.test_runner import drain
from tests.test_whole import meal, tool_names, use
from trackers.meals.models import MealItem
from trackers.water.models import Container, Drink

pytestmark = pytest.mark.django_db

GLASS = {"kind": "water", "container": "glass"}


@pytest.fixture(autouse=True)
def _on(settings, db):
    settings.LLM_CONVERSATION = True
    settings.LLM_CONTEXT_TOKENS = 65536
    conversation._brigit.has_read = False
    Container.objects.filter(name__in=("glass", "bottle")).update(ml=400)


def say(enqueue, text, *replies):
    entry = enqueue(text)
    client = ScriptedLLM(list(replies))
    drain(client)
    return Entry.objects.get(pk=entry.pk), client


def water(enqueue, text="glass of water"):
    return say(enqueue, text, use("log_drink", **GLASS), "Logged a glass.")


def last(client, n=-1):
    return client.calls[n]["messages"][-1]["content"]


def test_messages_join_one_conversation_that_only_grows(enqueue):
    first, one = water(enqueue)
    second, two = say(enqueue, "300g soup", meal(), "Logged soup.", "OK")
    assert first.status == second.status == "done"
    assert Conversation.objects.count() == 1
    before, after = one.calls[-1]["messages"], two.calls[0]["messages"]
    # what brigit read before is all still there, unchanged, so it needn't read it again
    assert after[: len(before)] == before
    assert one.calls[0]["tools"] == two.calls[0]["tools"]
    assert {"log_meal", "log_drink", "add_event", "ask_user", "remember"} <= set(
        tool_names(two.calls[0])
    )
    assert f"Message #{second.pk}, typed" in after[-1]["content"]
    assert after[-1]["content"].endswith("Exactly as typed:\n300g soup")
    job = second.jobs.get(kind="task")
    assert job.trackers == ["meals"] and MealItem.objects.get().source_job == job


def test_a_change_made_by_hand_is_told_before_the_next_message(enqueue):
    first, _ = water(enqueue)
    queue.undo(first)
    _, client = water(enqueue, "another glass of water")
    told = last(client, 0)
    assert "They changed these by hand" in told and f"#{first.pk} has nothing" in told
    _, client = water(enqueue, "one more glass of water")
    assert "by hand" not in last(client, 0)  # once is enough


def test_an_answer_comes_back_as_its_own_message_after_others(enqueue):
    ask = use("ask_user", question="How much soup?", tracker="meals")
    entry, _ = say(enqueue, "soup", ask)
    assert entry.status == "needs_input"
    water(enqueue)
    queue.answer(Clarification.objects.get(), "300 g")
    client = ScriptedLLM([meal(), "Logged soup.", "OK"])
    drain(client)
    sent = client.calls[0]["messages"]
    assert f"Message #{entry.pk} (“soup”" in sent[-1]["content"]
    assert "How much soup? 300 g" in sent[-1]["content"]
    # every call to a tool has its result straight after it
    for n, message in enumerate(sent):
        for offset, made in enumerate(message.get("tool_calls") or [], 1):
            assert sent[n + offset]["tool_call_id"] == made["id"]
    assert Entry.objects.get(pk=entry.pk).status == "done" and MealItem.objects.count() == 1


def test_a_skipped_question_is_mentioned(enqueue):
    ask = use("ask_user", question="How much soup?", tracker="meals")
    say(enqueue, "soup", ask)
    queue.dismiss(Clarification.objects.get())
    _, client = water(enqueue)
    assert "They skipped these" in last(client, 0) and "How much soup?" in last(client, 0)


def test_a_question_from_the_person_can_end_with_nothing_saved(enqueue):
    entry, client = say(enqueue, "how much water today?", "None yet.", "ANSWERED")
    job = entry.jobs.get(kind="task")
    assert entry.status == "done" and job.result == "None yet."
    assert last(client) == prompts.TALK_NOTHING_SAVED
    # something to log that brigit only talked about doesn't pass for logged
    entry, _ = say(enqueue, "went on a walk", "Logged your walk.", "ANSWERED")
    assert "Nothing was saved" in entry.jobs.get(kind="task").result
    entry, _ = say(enqueue, "went on a hike", "Logged your hike.", "I can't.")
    assert entry.status == "failed"


def test_nothing_is_left_behind_when_brigit_is_down(enqueue):
    water(enqueue)
    before = Conversation.objects.get().messages
    entry = enqueue("300g soup")
    job = queue.claim_next("t")
    from agent import runner

    runner.run_job(job, ScriptedLLM([]))
    job = queue.claim_next("t")
    with pytest.raises(LLMUnavailable):
        runner.run_job(job, ScriptedLLM([LLMUnavailable("down")]))
    assert Conversation.objects.get().messages == before
    queue.retry_later(job, "down")
    Job.objects.filter(pk=job.pk).update(available_at=None)
    drain(ScriptedLLM([meal(), "Logged.", "OK"]))
    assert Entry.objects.get(pk=entry.pk).status == "done"
    asked = [m for m in Conversation.objects.get().messages if m["role"] == "user"]
    assert sum(m["content"].endswith("Exactly as typed:\n300g soup") for m in asked) == 1


def fill(tokens=60000, turns=9):
    """Make the conversation long enough to condense."""
    Conversation.objects.filter(ended_at=None).update(tokens=tokens, turns=turns)


def later(hours):
    return timezone.now() + timedelta(hours=hours)


def test_a_long_conversation_is_condensed_when_idle_and_read_at_once(enqueue):
    entry, _ = water(enqueue)
    assert not conversation.idle(ScriptedLLM([]), later(60))  # days later, but still short
    fill()
    old = Conversation.objects.get()
    assert not conversation.idle(ScriptedLLM([]), timezone.now())  # they only just typed
    notes = f"- Their glass is 400 ml (#{entry.pk})"
    client = ScriptedLLM([f"SUMMARY:\n{notes}", "Ready."])
    assert conversation.idle(client, later(30))
    assert last(client, 0) == prompts.CONDENSE.format(notes=prompts.NO_NOTES, limit="5,000")
    assert client.calls[0]["messages"][:-1] == old.messages  # nothing to read again
    old.refresh_from_db()
    new = conversation.current()
    assert old.ended_at and new.pk != old.pk and new.warm
    opening = new.messages[1]["content"]
    assert notes in opening and f"#{entry.pk}, " in opening and "glass of water" in opening
    assert Memory.objects.get().source == "brigit"
    assert not conversation.idle(ScriptedLLM([]), later(60))  # nothing said: nothing to condense


def test_a_full_conversation_moves_on_before_the_next_message(enqueue):
    water(enqueue)
    Conversation.objects.update(tokens=60000)
    entry = enqueue("another glass of water")
    client = ScriptedLLM(["SUMMARY:\n- Drinks water (#1)", use("log_drink", **GLASS), "Logged."])
    drain(client)
    assert Entry.objects.get(pk=entry.pk).status == "done"
    assert Conversation.objects.count() == 2 and "- Drinks water" in str(client.calls[1])
    # the message itself isn't in the opening as well
    assert "another glass" not in client.calls[1]["messages"][1]["content"]


def test_filling_up_part_way_through_carries_on_in_a_new_one(enqueue):
    water(enqueue)
    full = LLMError("the request exceeds the available context size")
    entry, client = say(
        enqueue, "300g soup", meal(), full, "SUMMARY: Likes soup (#2)", "Logged soup.", "OK"
    )
    assert entry.status == "done" and MealItem.objects.count() == 1
    assert Conversation.objects.count() == 2
    assert "300g soup" in str(conversation.current().messages[3:])


def test_when_brigit_writes_no_notes_the_old_ones_stay(enqueue):
    Memory.objects.create(text="- Has two bikes (#3)")
    water(enqueue)
    Conversation.objects.update(tokens=60000)
    tool = AssistantMessage(tool_calls=use("find_meals", days=1).tool_calls)
    entry, _ = say(enqueue, "glass of water", tool, tool, use("log_drink", **GLASS), "Logged.")
    assert entry.status == "done" and Drink.objects.count() == 2
    assert Memory.objects.count() == 1
    assert "two bikes" in conversation.current().messages[1]["content"]


def test_an_edited_memory_is_told_at_the_next_message(enqueue):
    water(enqueue)
    Memory.objects.create(text="- Vegetarian", source="you")
    _, client = water(enqueue)
    assert "They edited your summary" in last(client, 0) and "Vegetarian" in last(client, 0)
    _, client = water(enqueue)
    assert "Vegetarian" not in last(client, 0)


def test_switching_a_tracker_off_starts_a_new_conversation(enqueue, settings):
    water(enqueue)
    settings.DAGDA_TRACKERS = ["water", "meals"]
    _, client = say(
        enqueue, "glass of water", "SUMMARY: Nothing yet", use("log_drink", **GLASS), "Done."
    )
    assert Conversation.objects.count() == 2
    assert "log_workout" not in tool_names(client.calls[1])


def test_the_call_log_leaves_out_what_was_there_before(enqueue):
    water(enqueue)
    entry, _ = water(enqueue)
    log = LLMCallLog.objects.filter(job__entry=entry).order_by("id").first()
    assert log.request["earlier_messages"] == 7  # its start, then four
    assert "Exactly as typed" in log.request["messages"][0]["content"]


def test_only_what_changed_in_a_tracker_is_said():
    before = "Foods: a; b; c; d\nToday so far: 400 ml\n[id 4] Fri Dinner"
    now = "Foods: b; a; c; e\nToday so far: 800 ml"
    assert conversation._line_changes(before, now) == [
        "Foods, new or changed: e",
        "Today so far: 800 ml",
        "No longer there: [id 4] Fri Dinner",
    ]


def test_an_undone_entry_read_again_says_so(enqueue):
    entry, _ = water(enqueue)
    queue.rerun(entry)
    client = ScriptedLLM([use("log_drink", **GLASS), "Logged."])
    drain(client)
    assert "the same message read again" in last(client, 0) and Drink.objects.count() == 1


def test_it_condenses_in_the_morning_when_an_average_day_might_not_fit(settings, monkeypatch):
    settings.LLM_CONTEXT_TOKENS = 65536  # 57536 of it usable
    monkeypatch.setattr(conversation, "average_day", lambda now: 4000)
    zone = timezone.get_current_timezone()
    at = lambda day, hour: datetime(2026, 12, day, hour, tzinfo=zone)  # noqa: E731
    conv = Conversation(started_at=at(14, 9), last_at=at(20, 23), tokens=53000, turns=20)
    assert not conversation.due(conv, at(21, 6))  # a day more fits
    conv.tokens = 54000
    assert not conversation.due(conv, at(21, 4))  # the Dagda day isn't over
    assert conversation.due(conv, at(21, 6))
    conv.tokens = 58000  # full already
    assert conversation.due(conv, at(21, 4))
    conv.turns = 2  # a small window: a new conversation is nearly full at once
    assert not conversation.due(conv, at(21, 6))


def test_an_average_day_is_worked_out_from_what_they_log(enqueue):
    now = timezone.now()
    ago = lambda n: now - timedelta(days=n)  # noqa: E731
    # 6 messages over 2 days, none on the others
    typed = [enqueue(f"message {n}") for n in range(6)]
    for n, entry in enumerate(typed):
        Entry.objects.filter(pk=entry.pk).update(created_at=ago(2 if n < 2 else 5))
    assert conversation.average_day(now) == 3 * conversation.USUAL_LOG  # nothing measured yet
    cache.clear()
    said = [{"role": "user", "content": "x" * 1000}] * 6
    conv = Conversation.objects.create(
        started_at=ago(5), last_at=ago(2), turns=8, tokens=9000, messages=[*said[:3], *said]
    )
    for entry in typed:
        Job.objects.create(entry=entry, kind="task", status="done", conversation=conv)
    # two thirds of the 9000 came after the opening: 1000 each, 3 a day
    assert conversation.average_day(now) == pytest.approx(3000, abs=10)


def test_the_tools_are_kept_as_json(enqueue):
    water(enqueue)
    conv = Conversation.objects.get()
    assert conv.tools == json.loads(json.dumps(conv.tools)) and not conversation._changed_rules(
        conv
    )


def test_what_brigit_knows_can_be_read_edited_and_put_back(client, django_user_model, enqueue):
    client.force_login(django_user_model.objects.create_user("ben", password="x"))
    entry, _ = water(enqueue)
    first = Memory.objects.create(
        text=f"About them:\n- Drinks from a 400 ml glass (#{entry.pk}, #999)"
    )
    page = client.get("/brigit/notes/").content.decode()
    assert (
        "Drinks from a 400 ml glass" in page and f'href="/entries/{entry.pk}/">#{entry.pk}' in page
    )
    assert "#999" not in page  # an entry that isn't there
    client.post("/brigit/memory/", {"text": "- Vegetarian\r\n"})
    assert Memory.objects.first().text == "- Vegetarian" and Memory.objects.first().source == "you"
    client.post("/brigit/memory/", {"text": "- Vegetarian"})
    assert Memory.objects.count() == 2  # nothing changed, so no new version
    old = client.get(f"/brigit/memory/?v={first.pk}").content.decode()
    assert "Use this one" in old and "400 ml glass" in old


def test_a_stretch_of_days_is_replayed_as_one_conversation(enqueue, settings, monkeypatch):
    settings.LLM_CONVERSATION = False
    start = timezone.now() - timedelta(days=3)
    ask = use("ask_user", question="How much soup?", tracker="meals")
    typed = []
    for n, text in enumerate(("soup", "glass of water", "another glass of water")):
        entry = enqueue(text)
        Entry.objects.filter(pk=entry.pk).update(created_at=start + timedelta(days=n))
        typed.append(entry.pk)
    settings.LLM_CONVERSATION = True
    job = Job.objects.create(entry_id=typed[0], kind="task", status="done")
    Clarification.objects.create(job=job, question="How much?", answer="300 g", status="answered")
    glass = use("log_drink", **GLASS)
    llm = ScriptedLLM(
        [ask, meal(), "Logged.", "OK", "SUMMARY:\n- Had soup (#1)", "Ready."]
        + [
            glass,
            "Logged.",
            "SUMMARY:\n- Had soup (#1)\n- A glass is 400 ml (#2)",
            "Ready.",
            glass,
            "Logged.",
        ]
    )
    monkeypatch.setattr(conversation, "due", lambda conv, now: conv.turns > 0)
    out = []
    rows = replay.talk(replay.typed_between(typed[0], typed[-1]), llm, out.append)
    assert not llm.replies and [r[1][1].status for r in rows] == ["done"] * 3
    assert rows[0][1][1].questions == [("How much soup?", "300 g")]
    days_of = [timezone.localtime(d.drunk_at).date() for d in Drink.objects.order_by("drunk_at")]
    assert (days_of[1] - days_of[0]).days == 1 and days_of[1] < timezone.localdate()
    text = "\n".join(out)
    assert text.count("## Condensed") == 2 and "> - Had soup (#1)\n> - A glass is 400 ml" in text
    assert list(Entry.objects.order_by("id").values_list("pk", flat=True)) == typed


# --- faults from the first run on the real brigit (Ben, 26 Dec) ---------------


def test_something_already_logged_ends_as_done_with_nothing_new(enqueue):
    say(enqueue, "300g soup for dinner", meal(), "Logged soup.", "OK")
    entry, _ = say(enqueue, "ate 300g soup for dinner", "That's already logged.", "ALREADY")
    assert entry.status == "done" and MealItem.objects.count() == 1
    assert entry.jobs.get(kind="task").result == "That's already logged. (Nothing new was saved.)"


def test_the_check_points_out_a_changed_weight_and_missing_tea(enqueue):
    # a typed weight was saved as another and checked as fine
    text = "300g soup, chicken 200g and a tea"
    fix = use("log_drink", kind="tea", container="mug")
    _, client = say(enqueue, text, meal(), "Logged.", fix, "Added the tea.")
    check = last(client, 2)
    assert "They typed 200g, which no record shows." in check
    assert "They mention tea, and there is none in Water" in check
    _, client = say(enqueue, "two 500ml ciders", meal("Cider", grams=1000), "Logged.", "OK")
    assert "no record shows" not in last(client)
    _, client = say(enqueue, "300g pasta for tea", meal("Pasta"), "Logged.", "OK")
    assert "mention tea" not in last(client)


def test_a_count_goes_to_the_food_it_belongs_to(enqueue):
    from agent.contract import ToolContext
    from trackers.meals.tracker import _typed_amounts

    def counts(text, *foods):
        entry = Entry(text=text)
        entry.save()
        found = _typed_amounts(ToolContext(now=timezone.now(), entry=entry), list(foods))
        return {food: n if unit == "servings" else f"{n:g} g" for food, (unit, n) in found.items()}

    drum, thigh = "smoked pork belly rib", "smoked pork belly slice (boneless)"
    text = "3 smoked pork belly ribs, portion of boneless smoked pork belly slice"
    assert counts(text, thigh, drum) == {drum: 3}
    assert counts("lunch 1400 cheese scone", "cheese scone") == {}
    assert counts("2 sausages with some rice", "rice", "pork sausage") == {"pork sausage": 2}
    # a time, a date, a length of time or energy is not how many there were
    for text in (
        "at 8 had a banana",
        "7 pm banana",
        "lunch 12:30 banana",
        "half six banana",
        "30 mins ago a banana",
        "25 dec banana",
        "105 kcal banana",
    ):
        assert counts(text, "banana") == {}, text
    assert counts("at 8 had 2 bananas", "banana") == {"banana": 2}
    assert counts("7 pm banana, 3 bananas later", "banana") == {"banana": 3}
    # a weight is grams, not 300 of them
    assert counts("300 g rice and 1.5 kg of chicken", "rice", "chicken") == {
        "rice": "300 g",
        "chicken": "1500 g",
    }


def test_nutrition_from_a_refused_call_is_kept_and_a_dated_dish_is_not_a_dish(enqueue):
    new = {"basis": "serving", "kcal": 150, "protein_g": 4, "carbs_g": 22, "fat_g": 5}
    dish = "Fish dinner 3 May 2026"
    first = {"food": "dumpling", "new_food": new, "dish": dish}
    entry, client = say(
        enqueue,
        "dinner 3 dumplings",
        use("log_meal", meal="dinner", items=[first]),
        use("log_meal", meal="dinner", items=[{"food": "dumpling", "servings": 3, "dish": dish}]),
        "Logged.",
        "OK",
    )
    item = MealItem.objects.get()
    assert entry.status == "done" and item.servings == 3 and item.dish is None
    assert '\\"servings\\": 3' in last(client, 1)


# --- faults from the second run (Ben, 26 Dec) ---------------------------------

NOTES = "- Four digits are a time (#1)\n- Two bikes (#2)\nAbout food:\n- Likes soup (#3)"


def test_only_notes_are_taken_as_notes():
    found = conversation._notes_in
    assert found("**SUMMARY:**\n\n- Two bikes") == found("Summary: - Two bikes") == "- Two bikes"
    assert found("All done!") is None and found("SUMMARY:") is None
    assert found("SUMMARY: " + "x" * 7000) is None  # far too long, so it is asked again


def test_condensing_with_nothing_new_keeps_the_same_version(enqueue):
    Memory.objects.create(text=NOTES, source="you")
    water(enqueue)
    fill()
    client = ScriptedLLM(["Here you go!", f"SUMMARY:\n{NOTES}", "Ready."])
    assert conversation.idle(client, later(30))
    assert NOTES in last(client, 0)
    assert last(client, 1).endswith(prompts.JUST_NOTES.format(limit="5,000"))
    assert Memory.objects.get().text == NOTES
    assert "Two bikes" in conversation.current().messages[1]["content"]


def test_a_food_logged_as_one_that_was_always_more_is_pointed_out(enqueue):
    new = {"basis": "serving", "kcal": 45, "protein_g": 4, "carbs_g": 0, "fat_g": 3}
    two = use("log_meal", meal="lunch", items=[{"food": "bacon", "servings": 2, "new_food": new}])
    say(enqueue, "2 bacon", two, "Logged.", "OK")
    one = use("log_meal", meal="snack", items=[{"food": "bacon"}])
    _, client = say(enqueue, "bacon on toast", one, "Logged.", "OK")
    assert "last time it was 2" in last(client, 1)
    _, client = say(enqueue, "just a bacon this time", one, "Logged.", "OK")
    assert "last time it was" not in last(client, 1)


def test_an_event_is_not_left_uncategorised_without_asking(enqueue):
    from trackers.calendar.models import Event

    add = use(
        "add_event", title="Drinks", date="tomorrow", start_time="20:00", category="Uncategorised"
    )
    ask = use("ask_user", question="Which category is Drinks?", tracker="calendar")
    entry, client = say(enqueue, "add drinks tomorrow at 2000", add, ask)
    assert entry.status == "needs_input" and Event.objects.count() == 1
    assert "Ask which category it is" in last(client, 1)
    # unless that's what they said
    _, client = say(enqueue, "add gig tomorrow at 2100, uncategorised", add, "Added.", "OK")
    assert "Ask which" not in last(client, 1)


class Watched(ScriptedLLM):
    """Runs `look` during each call, which takes `minutes`."""

    def __init__(self, replies, monkeypatch, look, minutes=0):
        super().__init__(replies)
        self.patch, self.look, self.minutes = monkeypatch, look, minutes

    def chat(self, *args, **kwargs):
        self.look()
        after = timezone.now() + timedelta(minutes=self.minutes)
        self.patch.setattr(timezone, "now", lambda: after)
        return super().chat(*args, **kwargs)


@pytest.fixture
def page(client, django_user_model):
    client.force_login(django_user_model.objects.create_user("ben", password="x"))
    return lambda url="/history/": client.get(url)


def test_brigit_condensing_and_reading_can_always_be_seen(page, enqueue, monkeypatch):
    water(enqueue)
    fill()
    seen = []

    def look():
        bell = page("/bell/").json()
        assert bell["running"] and bell["busy"]
        seen.append((page().content.decode(), page("/chat/").content.decode(), bell["entries"]))

    assert not page("/bell/").json()["running"]
    replies = ["SUMMARY: Drinks water (#1)", "Ready."]
    assert conversation.idle(Watched(replies, monkeypatch, look, minutes=5), later(30))
    assert all("brigit is condensing your conversation" in text for text in seen[0][:2])
    assert all("brigit is priming" in text for text in seen[1][:2])
    assert seen[0][2] != seen[1][2]  # so the open chat fetches it
    bell = page("/bell/").json()
    assert not bell["running"] and "brigit is" not in page("/chat/").content.decode()
    after = page().content.decode()
    assert "brigit condensed your conversation" in after and "It summed it up." in after
    assert (
        "1 message since" in after
        and "brigit finished priming" in after
        and "brigit is priming" not in after
    )
    assert "condensed your" not in page("/history/?s=failed").content.decode()


def test_a_read_brigit_still_remembered_is_not_kept(enqueue):
    assert conversation.idle(ScriptedLLM(["Ready."]))
    assert not Upkeep.objects.exists()


def test_history_is_honest_when_it_stops_or_fails(enqueue, monkeypatch):
    water(enqueue)
    fill()

    def typed():
        raise Cancelled("the entry was cancelled")

    assert conversation.idle(Watched([], monkeypatch, typed), later(30))
    assert not Upkeep.objects.exists()  # it had barely begun

    def later_typed():
        soon = timezone.now() + timedelta(minutes=3)
        monkeypatch.setattr(timezone, "now", lambda: soon)
        typed()

    assert conversation.idle(Watched([], monkeypatch, later_typed), later(30))
    stopped = Upkeep.objects.get()
    assert stopped.state == "stopped" and "you cancelled" in stopped.note
    for _go in range(2):  # another go replaces a failed one
        cache.clear()
        assert not conversation.idle(ScriptedLLM(["Lovely chat!", "Bye!"]), later(30))
        assert Upkeep.objects.count() == 2
    assert Upkeep.objects.first().state == "failed"


# --- read before the first message (Ben, 26 Dec) ------------------------------


def test_brigit_reads_everything_before_the_first_message(enqueue):
    client = ScriptedLLM(["Ready."])
    assert conversation.idle(client)
    conv = Conversation.objects.get()
    assert conv.warm and last(client, 0).endswith(prompts.TALK_READY)
    assert not conversation.idle(ScriptedLLM([]))  # once is enough
    _, client = water(enqueue)
    assert client.calls[0]["messages"][:3] == conv.messages  # what it read is still in front


def test_brigit_reads_it_again_after_a_restart(enqueue):
    water(enqueue)
    before = Conversation.objects.get().messages
    assert not conversation.idle(ScriptedLLM([]))

    class Restarting(ScriptedLLM):
        running = False

        def up(self):
            return self.running

    client = Restarting(["Ready."])
    assert not conversation.idle(client) and not client.calls  # down: nothing to ask yet
    client.running = True
    assert conversation.idle(client)
    assert client.calls[0]["messages"][:-1] == before
    assert last(client, 0) == prompts.TALK_CATCH_UP
    assert Conversation.objects.get().messages == before  # and none of it is kept
    assert not conversation.idle(client)


def test_after_an_update_it_condenses_and_reads_the_new_rules_before_a_message(enqueue):
    water(enqueue)
    conv = Conversation.objects.get()
    conv.messages[0]["content"] += " An older rule."
    conv.save()
    conversation._brigit.has_read = False
    client = ScriptedLLM(["SUMMARY: Drinks water.", "Ready."])
    assert conversation.idle(client)
    new = conversation.current()
    assert new.pk != conv.pk and new.warm and not conversation._changed_rules(new)


@pytest.mark.parametrize(("status", "up"), [(200, True), (404, True), (503, False)])
def test_brigit_is_up_once_its_model_is_loaded(status, up):
    seen = []

    class Server(BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append(self.path)
            self.send_response(status)
            self.end_headers()

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Server)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    client = LlamaCppClient(f"http://127.0.0.1:{server.server_port}/v1")
    assert client.up() is up and seen == ["/v1/health"]
    server.shutdown()
    server.server_close()
    assert not client.up()


def test_a_log_waits_for_condensing_and_priming(enqueue, monkeypatch):
    from agent import llm

    water(enqueue)
    fill()
    stops = []

    def look():
        enqueue("300g soup")
        check = getattr(llm._watch, "check", None)
        stops.append(bool(check and check()))

    client = Watched(["SUMMARY: Drinks water.", "Ready."], monkeypatch, look)
    assert conversation.idle(client, later(30))  # both, without letting go in between
    assert stops == [False, False] and conversation.current().warm


# --- notes in its own way (Ben, 26 Dec) ---------------------------------------


def _condense(enqueue, *replies):
    Memory.objects.create(text=NOTES)
    water(enqueue)
    fill()
    client = ScriptedLLM([*replies, "Ready."])
    assert conversation.idle(client, later(30)) and not client.replies
    return client, Memory.objects.first().text


def test_brigit_can_write_its_notes_again_its_own_way(enqueue):
    new = "# How they write\n\nFour digits are a time.\n\nThey have two bikes, and like soup (#3)."
    client, text = _condense(enqueue, f"SUMMARY:\n{new}")
    assert text == new and len(client.calls) == 2  # nothing left out, so nothing to ask
    assert new in conversation.current().messages[1]["content"]


def test_notes_in_paragraphs_read_as_paragraphs(page):
    Memory.objects.create(text="## Food\nLikes soup, not stew.\n- Two bikes")
    text = page("/brigit/notes/").content.decode()
    assert '<p class="is-head">Food' in text and '<p class="">Likes soup, not stew.' in text


def test_the_page_shows_how_full_the_context_is(enqueue, logged_in, settings):
    settings.LLM_CONTEXT_TOKENS = 65536
    assert conversation.usage() is None  # nothing has started yet
    assert 'id="context"' not in logged_in.get("/brigit/notes/").content.decode()
    say(enqueue, "300g soup", meal(), "Logged soup.", "OK")
    Conversation.objects.update(tokens=39074)
    cache.set(f"conversation:average-day:{days.day_of(timezone.now())}", 5430)
    use = conversation.usage()
    assert (use["used"], use["percent"], use["condense_at"]) == (39074, 60, 57536)
    assert use["opening"] + use["added"] == 39074 and use["added"] > 0
    assert use["days"] == 3
    page = logged_in.get("/brigit/notes/").content.decode()
    assert "39,074" in page and "of 65,536 tokens" in page
    assert "Room for about 3 more days" in page
    small = logged_in.get("/chat/").content.decode()
    assert "context is 60% full" in small and "39,074 of 65,536 tokens" in small
    Conversation.objects.update(tokens=55000)
    assert "There isn't room for another one" in logged_in.get("/brigit/notes/").content.decode()
    Conversation.objects.update(tokens=0)
    assert conversation.usage()["counted"] is False
    settings.LLM_CONVERSATION = False
    assert conversation.usage() is None
    assert "ch-context" not in logged_in.get("/chat/").content.decode()
