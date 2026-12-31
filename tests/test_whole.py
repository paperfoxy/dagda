"""One brigit for the whole message (agent.whole; Ben, 23 Dec: "more like an agent layer")."""

import json
from collections import Counter
from datetime import timedelta

import pytest

from agent import prompts, whole
from agent.llm import AssistantMessage, ScriptedLLM, call
from agent.registry import registry
from journal import queue
from journal.models import Clarification, Entry, Job, Note, Revision
from tests.test_runner import drain
from trackers.calendar.models import Event
from trackers.meals.models import Food, Meal, MealItem
from trackers.water.models import Container, Drink

pytestmark = pytest.mark.django_db

FOOD = {"basis": "100g", "kcal": 150, "protein_g": 5, "carbs_g": 30, "fat_g": 1}
SERVING = {**FOOD, "basis": "serving", "serving_label": "1 roll"}


@pytest.fixture(autouse=True)
def _on(settings, db):
    settings.LLM_WHOLE_MESSAGE = True
    Container.objects.filter(name__in=("glass", "bottle")).update(ml=400)


def route(*trackers, mode="change"):
    return json.dumps({"trackers": list(trackers), "mode": mode})


def use(tool, /, **args):
    return AssistantMessage(tool_calls=[call(tool, **args)])


def meal(food="Soup", meal="dinner", **item):
    item = {"food": food, "new_food": FOOD, **(item or {"grams": 300})}
    return use("log_meal", meal=meal, items=[item])


def run(enqueue, text, *replies):
    entry = enqueue(text)
    client = ScriptedLLM(list(replies))
    drain(client)
    return Entry.objects.get(pk=entry.pk), client


def tool_names(sent):
    return [t["function"]["name"] for t in sent["tools"]]


def test_the_message_reaches_brigit_as_typed_with_both_trackers_tools(enqueue):
    text = "300g soup for dinner and a glass of water"
    entry, client = run(
        enqueue,
        text,
        route("water"),
        meal(),
        use("log_drink", kind="water", container="glass"),
        "Logged both.",
        "Logged soup and a glass of water.",
    )
    assert entry.status == "done"
    job = entry.jobs.get(kind="task")
    # "dinner" brings meals in even though brigit only picked water
    assert job.trackers == ["meals", "water"] and job.is_whole
    sent = client.calls[1]
    assert sent["messages"][1]["content"].endswith(text)
    assert {"log_meal", "log_drink", "ask_user", "open_tracker"} <= set(tool_names(sent))
    assert "add_event" not in tool_names(sent)
    assert "## Meals (meals)" in sent["messages"][0]["content"]
    assert MealItem.objects.get().source_job == job and Drink.objects.get().source_job == job


def test_it_compares_what_it_saved_with_the_message_and_can_fix_it(enqueue):
    entry, client = run(
        enqueue,
        "two 500ml ciders",
        route("meals"),
        meal("Cider", "snack", grams=568),
        "Logged.",
        use("find_meals", days=1),
        "Logged two ciders.",
    )
    check = client.calls[3]["messages"][-1]["content"]
    assert check.startswith(prompts.CHECKING)
    assert "two 500ml ciders" in check and "568 g Cider" in check
    # once only: the last reply ended it
    assert entry.jobs.get(kind="task").result == "Logged two ciders."


def test_a_check_answered_ok_keeps_what_brigit_said_before_it(enqueue):
    entry, _ = run(enqueue, "300g soup", route("meals"), meal(), "Logged your soup.", "OK.")
    assert entry.jobs.get(kind="task").result == "Logged your soup."
    again = meal("Bread", "dinner", grams=100)
    entry, _ = run(enqueue, "300g soup, 100g bread", route("meals"), meal(), "Done.", again, "OK")
    assert "Bread" in entry.jobs.get(kind="task").result


def test_a_simple_message_is_not_checked(enqueue):
    glass = use("log_drink", kind="water", container="glass")
    entry, client = run(enqueue, "glass of water", route("water"), glass, "Logged.")
    assert entry.status == "done" and len(client.calls) == 3


def test_it_can_open_a_tracker_it_was_not_given(enqueue):
    entry, client = run(
        enqueue,
        "finished water bottle",
        route(),
        use("open_tracker", tracker="water"),
        use("log_drink", kind="water", container="bottle"),
        "Logged a bottle.",
    )
    assert entry.status == "done" and Drink.objects.count() == 1
    assert "No tracker is open yet" in client.calls[1]["messages"][0]["content"]
    assert "log_drink" not in tool_names(client.calls[1])
    assert "log_drink" in tool_names(client.calls[2])
    opened = json.loads(client.calls[2]["messages"][-1]["content"])
    assert "Water and tea they drank" in opened["data"]["rules"]


def test_opening_only_is_not_saving(enqueue):
    entry, _ = run(
        enqueue, "hmm", route(), use("open_tracker", tracker="water"), "Done!", "Nothing fits."
    )
    assert entry.status == "failed"
    assert "Nothing fits." in entry.jobs.get(kind="task").error


def test_a_tool_of_a_tracker_that_is_not_open_is_refused(enqueue):
    entry, _ = run(
        enqueue, "dinner at 7", route("meals"), use("add_event", title="Dinner"), "No.", "No."
    )
    assert entry.status == "failed" and not Event.objects.exists()


def test_questions_pause_and_carry_on_with_every_tool(enqueue, settings):
    settings.LLM_SECOND_LOOK = True
    question = use("ask_user", question="How much soup?", tracker="meals")
    entry, _ = run(enqueue, "soup and water for lunch", route("meals", "water"), question, question)
    assert entry.status == "needs_input"
    asked = Clarification.objects.get()
    assert asked.choices[-1] == prompts.ESTIMATE
    queue.answer(asked, "300 g")
    client = ScriptedLLM(
        [
            meal(meal="lunch"),
            use("log_drink", kind="water", container="glass"),
            "Logged.",
            "Logged both.",
        ]
    )
    drain(client)
    assert Entry.objects.get(pk=entry.pk).status == "done"
    assert {"remember", "log_drink"} <= set(tool_names(client.calls[0]))
    assert Meal.objects.count() == Drink.objects.count() == 1


def test_the_last_button_follows_the_tracker_asked_about(enqueue):
    gym = use("ask_user", question="How long were you there?", tracker="Gym")
    entry, _ = run(enqueue, "gym then soup", route("exercise", "meals"), gym)
    assert Clarification.objects.get().choices == [prompts.LEAVE_BLANK]


def test_undo_and_stop_take_back_every_trackers_records(enqueue):
    entry, _ = run(
        enqueue,
        "300g soup and a glass of water",
        route("meals", "water"),
        meal(),
        use("log_drink", kind="water", container="glass"),
        "Logged.",
        "Logged.",
    )
    assert queue.undo(entry) == 2
    assert not MealItem.objects.exists() and not Drink.objects.exists()


def test_changes_are_filed_under_the_tracker_that_made_them(enqueue):
    run(enqueue, "300g soup for dinner", route("meals"), meal(), "Logged.", "Logged.")
    pk = Meal.objects.get().pk
    entry, _ = run(
        enqueue,
        "delete dinner",
        route("meals", "calendar"),
        use("delete_meal", meal_id=pk),
        "Deleted.",
    )
    assert Revision.objects.filter(entry=entry, tracker="meals").exists()
    assert [t.slug for t, _ in queue.entry_records(entry)] == ["meals"]


def test_a_question_only_gets_lookup_tools_and_saves_nothing(enqueue):
    entry, client = run(
        enqueue, "how much protein today?", route("meals", mode="ask"), "None yet today."
    )
    assert entry.status == "done"
    assert "log_meal" not in tool_names(client.calls[1])


def test_recent_messages_are_shown_with_what_they_saved(enqueue):
    run(enqueue, "300g soup for dinner", route("meals"), meal(), "Logged.", "Logged.")
    _, client = run(enqueue, "save that as a recipe", route("meals"), "No.", "No.")
    shown = client.calls[1]["messages"][1]["content"]
    assert "Their last messages:" in shown
    assert "“300g soup for dinner” saved Meals: Dinner" in shown


def test_a_message_still_waiting_is_not_shown_as_failed(enqueue):
    run(enqueue, "soup", route("meals"), use("ask_user", question="How much?", tracker="meals"))
    _, client = run(enqueue, "hmm", route("meals"), "No.", "No.")
    assert "“soup” saved nothing yet" in client.calls[1]["messages"][1]["content"]


def test_the_usual_is_shown_and_its_amounts_can_be_logged_again(enqueue):
    old, _ = run(
        enqueue, "chips 200g and beans 100g", route("meals"), meal("Chips"), "Logged.", "Logged."
    )
    Entry.objects.filter(pk=old.pk).update(created_at=old.created_at - timedelta(days=4))
    entry, client = run(
        enqueue, "chips and beans", route("meals"), meal("Chips"), "Logged.", "Logged."
    )
    assert "Earlier messages like this one:" in client.calls[1]["messages"][1]["content"]
    assert entry.status == "done" and MealItem.objects.filter(source_entry=entry).exists()


def test_with_nothing_like_it_before_an_amount_is_still_refused(enqueue):
    ask = use("ask_user", question="How much?", tracker="meals")
    entry, _ = run(enqueue, "chips and beans", route("meals"), meal("Chips"), ask)
    assert entry.status == "needs_input" and not MealItem.objects.exists()


def test_gym_numbers_never_come_from_an_earlier_session(enqueue):
    from django.utils import timezone

    from agent.amounts import gave_numbers
    from agent.contract import ToolContext

    old = enqueue("leg day squats 100kg")
    Entry.objects.filter(pk=old.pk).update(created_at=old.created_at - timedelta(days=7))
    new = enqueue("leg day squats")
    job = Job.objects.create(entry=new, kind="task", mode="change", trackers=["exercise"])
    ctx = ToolContext(now=timezone.now(), entry=new, job=job, tracker="exercise")
    assert not gave_numbers(ctx)


def test_what_it_learns_goes_to_the_tracker_it_names(enqueue):
    ask = use("ask_user", question="What is a PHC?", tracker="meals")
    entry, _ = run(enqueue, "drank a phc", route("meals", "water"), ask)
    queue.answer(Clarification.objects.get(), "hot chocolate with protein, 400 g")
    learn = use("remember", phrase="phc", meaning="protein hot chocolate", tracker="meals")
    drain(ScriptedLLM([learn, meal("PHC", "snack", grams=400), "Logged."]))
    assert Note.objects.get().tracker == "meals"


def test_a_reply_that_is_not_a_route_still_reads_the_message(enqueue):
    glass = use("log_drink", kind="water", container="glass")
    opened = use("open_tracker", tracker="water")
    entry, _ = run(enqueue, "glass of water", "Water!", "Water!", opened, glass, "Logged.")
    assert entry.status == "done"


def test_tool_names_are_unique_across_trackers():
    names = Counter(t.name for tracker in registry.all() for t in tracker.tools())
    assert not [name for name, n in names.items() if n > 1]
    assert not {whole.OPEN, "ask_user", "remember"} & set(names)


def test_pages_name_the_trackers(enqueue, logged_in):
    entry, _ = run(
        enqueue, "300g soup and water", route("meals", "water"), meal(), "Logged.", "Logged."
    )
    page = logged_in.get(entry.get_absolute_url()).content.decode()
    assert "MEALS AND WATER" in page
    assert logged_in.get("/").status_code == 200


# --- faults from Ben's log that don't depend on the switch ---------------------


def _event():
    from django.utils import timezone

    from trackers.calendar.models import Calendar

    now = timezone.now()
    return Event.objects.create(
        calendar=Calendar.default(), title="DnD", start=now, end=now + timedelta(hours=1)
    )


def _category_job(event):
    entry = Entry.objects.create(text="Event with no category: DnD", source="calendar")
    return Job.objects.create(
        entry=entry, kind="task", mode="change", tracker="calendar", instruction="Set it"
    )


def test_a_blank_category_is_asked_about_not_taken_as_the_persons_choice():
    event = _event()
    job = _category_job(event)
    drain(
        ScriptedLLM(
            [
                use("set_event_category", event_id=event.pk, category=""),
                use("ask_user", question="Which category is DnD?"),
            ]
        )
    )
    event.refresh_from_db()
    assert not event.category_left
    queue.answer(job.clarifications.get(), "Leave uncategorised")
    drain(
        ScriptedLLM(
            [use("set_event_category", event_id=event.pk, category="Uncategorised"), "Left it."]
        )
    )
    event.refresh_from_db()
    assert event.category_left


def test_body_water_in_kg_is_kept_as_a_percentage(enqueue):
    from trackers.weight.models import WeighIn

    log = use("log_weigh_in", weight=100, water_kg=45)
    entry, _ = run(enqueue, "weigh in 100kg, 45 w", route("weight"), log, "Logged.", "Logged.")
    assert WeighIn.objects.get().water_pct == 45


def test_a_portions_label_is_not_saved_per_100_g(enqueue):
    per_100 = use("save_food", name="Nachos", nutrition={**FOOD, "kcal": 620}, from_person=True)
    portion = use("save_food", name="Nachos", nutrition={**SERVING, "kcal": 620}, from_person=True)
    entry, client = run(
        enqueue,
        "nachos, one portion: 620 kcal, 30g carbs, 5g protein, 1g fat",
        route("meals"),
        per_100,
        portion,
        use("log_meal", meal="dinner", items=[{"food": "Nachos", "servings": 1}]),
        "Logged.",
        "Logged.",
    )
    assert Food.objects.get().basis == "serving"
    assert entry.status == "done"


def ask_two(enqueue, *more):
    ask = use(
        "ask_user",
        questions=[
            {"question": "What does the protein bar's label say?"},
            {"question": "And the yoghurt's?", "choices": ["60 kcal, P 10 g, C 4 g, F 0 g"]},
        ],
        tracker="meals",
    )
    entry, _ = run(enqueue, "protein bar and a yoghurt", route("meals"), ask)
    return entry, list(Clarification.objects.all())


def test_brigit_can_open_a_prompt_per_food_and_gets_the_answers_together(enqueue):
    entry, (bar, yoghurt) = ask_two(enqueue)
    assert entry.status == "needs_input"
    assert bar.choices == [prompts.ESTIMATE] and yoghurt.choices[-1] == prompts.ESTIMATE

    queue.answer(yoghurt, "60 kcal, P 10 g")
    job = entry.jobs.get(kind="task")
    assert job.status == "needs_input"  # the bar is still open
    assert queue.claim_next("w") is None

    queue.answer(bar, "200 kcal, P 20 g")
    client = ScriptedLLM([meal("Bar", "snack", servings=1), "Logged.", "OK"])
    drain(client)
    replies = [m for m in client.calls[0]["messages"] if m["role"] == "tool"]
    assert len(replies) == 1  # one call, one result
    said = json.loads(replies[0]["content"])["message"]
    assert "protein bar's label say? 200 kcal, P 20 g" in said
    assert said.index("200 kcal") < said.index("And the yoghurt's? 60 kcal")


def test_skipping_one_of_several_questions_keeps_the_others(enqueue):
    entry, (bar, yoghurt) = ask_two(enqueue)
    queue.answer(bar, "200 kcal")
    queue.dismiss(yoghurt)
    job = entry.jobs.get(kind="task")
    assert job.status == "queued"
    assert prompts.SKIPPED_QUESTION in json.loads(job.messages[-1]["content"])["message"]


def test_skipping_all_of_them_ends_the_task(enqueue):
    entry, (bar, yoghurt) = ask_two(enqueue)
    queue.dismiss(bar)
    assert entry.jobs.get(kind="task").status == "needs_input"
    queue.dismiss(yoghurt)
    assert entry.jobs.get(kind="task").status == "done"


def test_questions_asked_together_are_one_alert(enqueue):
    from django.utils import timezone

    from alerts.core import _question_waiting

    _, (bar, _yoghurt) = ask_two(enqueue)
    later = timezone.now() + timedelta(minutes=5)
    (event,) = _question_waiting(later, {})
    assert event.text.endswith("(and 1 more)")
    queue.answer(bar, "200 kcal")
    (rest,) = _question_waiting(later, {})
    assert rest.dedupe == event.dedupe and "yoghurt" in rest.text


def test_questions_for_different_trackers_each_get_their_own_last_button(enqueue):
    ask = use(
        "ask_user",
        questions=[
            {"question": "What weight was the bench?", "tracker": "exercise"},
            {"question": "How far was the run?", "tracker": "activity"},
        ],
    )
    run(enqueue, "bench 3x8 then ran home", route("exercise", "activity"), ask)
    weight, run_home = Clarification.objects.all()
    assert weight.choices == [prompts.LEAVE_BLANK] and run_home.choices == [prompts.ESTIMATE]


def test_nothing_to_log_is_fine_once_the_person_was_asked(enqueue):
    ask = use("ask_user", question="Anything to log, or just letting off steam?")
    entry, _ = run(enqueue, "knackered", route(), ask)
    question = Clarification.objects.get()
    assert question.choices == [prompts.NOTHING_TO_LOG]
    queue.answer(question, "just moaning")
    drain(ScriptedLLM(["No problem.", "Nothing to log then."]))
    entry = Entry.objects.get(pk=entry.pk)
    assert entry.status == "done"
    assert entry.jobs.get(kind="task").result == "Nothing to log then."


def test_brigit_sees_its_own_side_of_earlier_messages(enqueue):
    run(enqueue, "hows my protein", route("meals", mode="ask"), "About 90 g so far.")
    run(enqueue, "soup", route("meals"), use("ask_user", question="How much?", tracker="meals"))
    _, client = run(enqueue, "300 g", route("meals"), "No.", "No.")
    seen = client.calls[1]["messages"][1]["content"]
    assert "You said: “About 90 g so far.”" in seen
    assert "You asked, not answered yet: “How much?”" in seen


def test_the_same_as_yesterday_uses_the_amounts_in_the_records(enqueue):
    run(enqueue, "250g soup for lunch", route("meals"), meal(meal="lunch", grams=250), "Ok.", "OK")
    entry, _ = run(
        enqueue,
        "same lunch as last time",
        route("meals"),
        use("find_meals", days=3),
        use("log_meal", meal="lunch", items=[{"food": "Soup", "grams": 250}]),
        "Logged the soup again.",
    )
    assert entry.status == "done"
    assert not Clarification.objects.exists() and MealItem.objects.count() == 2
    # Gym never takes last week's weights for today's
    entry, _ = run(
        enqueue,
        "same bench again",
        route("exercise"),
        use("log_workout", exercises=[{"name": "Bench", "sets": [{"reps": 8, "weight_kg": 80}]}]),
        "No.",
        "No.",
    )
    assert entry.status == "failed"


def test_the_tools_never_change_part_way(enqueue):
    """They come first in the prompt: one more after an answer cost a 15 minute re-read."""
    ask = use("ask_user", question="How much soup?", tracker="meals")
    entry, client = run(enqueue, "soup", route("meals"), ask)
    before = client.calls[1]["tools"]
    queue.answer(Clarification.objects.get(), "300 g")
    client = ScriptedLLM([meal(), "Logged.", "Logged."])
    drain(client)
    assert all(sent["tools"] == before for sent in client.calls)


def test_nothing_is_remembered_before_an_answer(enqueue):
    learn = use("remember", phrase="soup", meaning="tomato soup", tracker="meals")
    entry, _ = run(enqueue, "300g soup", route("meals"), learn, meal(), "Logged.", "OK")
    refused = entry.jobs.get(kind="task").tool_calls.get(tool="remember")
    assert not refused.ok and "haven't answered" in refused.message
    assert not Note.objects.exists()


def test_a_check_that_ends_in_ok_keeps_the_earlier_reply(enqueue):
    long = "The log matches exactly: 300 g soup. All logged as requested. OK"
    entry, _ = run(enqueue, "300g soup", route("meals"), meal(), "Logged your soup.", long)
    assert entry.jobs.get(kind="task").result == "Logged your soup."


def test_after_midnight_it_is_told_which_evening_7pm_was():
    from datetime import datetime

    from django.utils import timezone

    from agent.runner import _now_text

    at = timezone.make_aware(datetime(2026, 12, 23, 0, 45))
    text = _now_text(at)
    assert "today is still Tuesday 22 December 2026" in text
    assert "19:00 on Tuesday 22 December" in text and "yesterday is it Monday 21 December" in text


# --- what the overnight replay of 23 December got wrong ------------------------


def at_night(entry, day=18, hour=1, minute=10):
    from datetime import datetime

    from django.utils import timezone

    entry.created_at = timezone.make_aware(datetime(2026, 12, day, hour, minute))
    entry.save(update_fields=["created_at"])


def run_at(enqueue, text, *replies, **when):
    entry = enqueue(text)
    at_night(entry, **when)
    client = ScriptedLLM(list(replies))
    drain(client)
    entry.refresh_from_db()
    return entry, client


def cider(**more):
    new = {"basis": "100g", "kcal": 43, "protein_g": 0, "carbs_g": 4, "fat_g": 0}
    return use(
        "log_meal", meal="snack", items=[{"food": "cider", "grams": 1704, "new_food": new}], **more
    )


def test_yesterday_after_midnight_is_questioned_once(enqueue):
    """Entry 114, typed at 01:10 on Friday, went on Wednesday."""
    entry, _ = run_at(
        enqueue, "snack, three pints of cider", route("meals"), cider(date="yesterday"),
        cider(date="today"), "Logged.", "OK",
    )  # fmt: skip
    assert Meal.objects.get().date.isoformat() == "2026-12-17"
    refused = entry.jobs.get(kind="task").tool_calls.filter(ok=False).get()
    assert refused.message.startswith("Check the day") and "Thursday 17 December" in refused.message


def test_it_may_still_mean_the_day_before(enqueue):
    twice = [cider(date="yesterday"), cider(date="yesterday")]
    run_at(enqueue, "three pints of cider", route("meals"), *twice, "Logged.", "OK")
    assert Meal.objects.get().date.isoformat() == "2026-12-16"


@pytest.mark.parametrize("words", ["yesterday three pints of cider", "wed 3 pints of cider"])
def test_an_earlier_day_they_named_is_not_questioned(enqueue, words):
    entry, _ = run_at(
        enqueue, words, route("meals"), cider(date="2026-12-16"), "Logged.", "OK"
    )  # fmt: skip
    assert not entry.jobs.get(kind="task").tool_calls.filter(ok=False).exists()


def test_fried_is_not_a_friday(enqueue):
    from agent.runner import _EARLIER_DAY

    assert not _EARLIER_DAY.search("3 korean fried chicken, satay, sunflower seeds, 2 marshmallows")
    assert _EARLIER_DAY.search("fri: chips") and _EARLIER_DAY.search("dinner 21 dec")


def test_food_sent_without_a_weight_is_named_with_an_example(enqueue):
    """Entry 6: told only to "give grams", brigit sent the same call 16 times."""
    new = {"basis": "100g", "kcal": 30, "protein_g": 3, "carbs_g": 4, "fat_g": 0}
    bare = use(
        "log_meal", meal="dinner",
        items=[{"food": "broccoli", "new_food": new}, {"food": "leek", "new_food": new}],
    )  # fmt: skip
    entry, _ = run(enqueue, "80g broccoli, 50g leek", route("meals"), *[bare] * 9)
    calls = entry.jobs.get(kind="task").tool_calls.all()
    assert "broccoli, leek" in calls[0].message and '"grams": <' in calls[0].message
    assert len(calls) == 5  # then it stops, rather than use every round
    assert entry.status == "failed"


def test_the_same_refusal_again_says_so(enqueue):
    ask = use("open_tracker", tracker="nope")
    entry, client = run(enqueue, "300g soup", route("meals"), ask, ask, meal(), "Logged.", "OK")
    told = [m["content"] for m in client.calls[-1]["messages"] if m.get("role") == "tool"]
    assert "Refused 2 times" not in told[0] and "Refused 2 times" in told[1]
    assert entry.status == "done"


def test_a_question_written_as_a_reply_is_sent_back(enqueue, settings):
    """Entry 126 ended as done with only the food's nutrition saved."""
    settings.LLM_SECOND_LOOK = True
    new = {"basis": "serving", "kcal": 150, "protein_g": 20, "carbs_g": 10, "fat_g": 2}
    save = use("save_food", name="yogurt pouch", nutrition=new)
    ask = use("ask_user", question="How many pouches?", tracker="meals")
    entry, client = run(
        enqueue, "yogurt pouch", route("meals"), save, ask, "I need to know how many.",
        use("log_meal", meal="snack", items=[{"food": "yogurt pouch", "servings": 1}]), "Logged.",
    )  # fmt: skip
    assert Meal.objects.count() == 1 and entry.status == "done"


def test_the_same_breakfast_two_days_running_keeps_its_ketchup(enqueue):
    """Entry 81: the last day and a half of messages didn't count as earlier ones."""
    run(enqueue, "roll with 300g soup", route("meals"), meal(), "Logged.", "OK")
    entry, _ = run(enqueue, "soup with a roll", route("meals"), meal(), "Logged.")
    assert not entry.jobs.get(kind="task").tool_calls.filter(ok=False).exists()


def test_a_label_that_gives_the_weight_takes_grams():
    from trackers.meals import services

    values = services.FoodValues(
        basis="serving", kcal=17, protein_g=0, carbs_g=4, fat_g=0,
        serving_label="1 tablespoon (15g)",
    )  # fmt: skip
    ketchup, _ = services.save_food("ketchup", values, estimate=True)
    assert services._pick_amount(ketchup, 30, None) == (None, 2)


def test_a_day_at_the_forge_is_not_a_walk(enqueue):
    from trackers.activity.models import Activity

    def went(kind):
        return use("log_activity", kind=kind, start_time="11:00", duration_minutes=450)

    text = "log in out and about: forge 1100 to 1830"
    run_at(
        enqueue, text, route("activity"), went("walk"), went("forge"), "Logged.", "OK", hour=20
    )  # fmt: skip
    activity = Activity.objects.get()
    assert activity.kind == "forge" and activity.distance_m is None


def test_tea_with_no_size_is_pointed_to_the_mug(enqueue):
    from trackers.water.models import Container, Drink

    Container.objects.update_or_create(name="mug", defaults={"ml": 320})
    entry, _ = run(
        enqueue, "oolong tea", route("water"), use("log_drink", kind="tea"),
        use("log_drink", kind="tea", container="mug"), "Logged.",
    )  # fmt: skip
    assert Drink.objects.get().ml == 320
    assert '"mug"' in entry.jobs.get(kind="task").tool_calls.filter(ok=False).get().message


def test_impossible_body_water_is_kg(enqueue):
    from trackers.weight.models import WeighIn

    text = "weigh in. 127.8kg, 52.82kg f, 37.13kg m, 55.77 w"
    sent = {"weight": 127.8, "fat_kg": 52.82, "muscle_kg": 37.13}
    run(
        enqueue, text, route("weight"), use("log_weigh_in", **sent, water_pct=55.77),
        use("log_weigh_in", **sent, water_kg=55.77), "Logged.", "OK",
    )  # fmt: skip
    assert WeighIn.objects.get().water_pct == 43.6


def test_a_blank_dish_means_on_its_own(enqueue):
    from trackers.meals import services

    run(enqueue, "300g soup", route("meals"), meal(), "Logged.", "OK")
    saved = Meal.objects.get()
    with pytest.raises(ValueError, match="leave dish out"):
        services._item(saved, "Soup", "Lunch bowl")
    assert services._item(saved, "Soup", "").food.name == "Soup"


# --- the second replay, 24 December --------------------------------------------


def test_forge_gets_its_length_from_the_times_and_no_distance(enqueue):
    from trackers.activity.models import Activity

    def went(**more):
        return use("log_activity", kind="out and about", start_time="11:00", notes="forge", **more)

    text = "log in out and about: forge 1100 to 1830"
    entry, _ = run_at(
        enqueue, text, route("activity"), went(), went(), went(end_time="18:30"), "Logged.", "OK",
        hour=20,
    )  # fmt: skip
    activity = Activity.objects.get()
    assert activity.duration_s == 450 * 60 and activity.distance_m is None
    told = entry.jobs.get(kind="task").tool_calls.filter(ok=False).last().message
    assert "start_time and end_time" in told


def test_a_walk_still_gets_its_distance(enqueue):
    from trackers.activity.models import Activity

    walk = use("log_activity", kind="walk", duration_minutes=60)
    run(enqueue, "walked for 60 min", route("activity"), walk, "Logged.", "OK")
    assert Activity.objects.get().distance_estimated


def test_two_sausages_are_not_saved_as_one(enqueue):
    new = {"basis": "serving", "kcal": 238, "protein_g": 18, "carbs_g": 1, "fat_g": 23}
    new["serving_label"] = "1 sausage"
    bare = use("log_meal", meal="dinner", items=[{"food": "Sausage", "new_food": new}])
    both = [{"food": "Sausage", "new_food": new, "servings": 2}]
    text = "dinner: 80g broccoli, 2 pork sausages"
    entry, _ = run(
        enqueue, text, route("meals"), bare, use("log_meal", meal="dinner", items=both),
        "Logged.", "OK",
    )  # fmt: skip
    assert Meal.objects.get().items.get().servings == 2
    assert "they typed 2" in entry.jobs.get(kind="task").tool_calls.filter(ok=False).get().message


def test_a_meal_is_copied_exactly_into_a_recipe(enqueue):
    from trackers.meals import services
    from trackers.meals.models import Food

    dry = services.FoodValues(
        basis="100g", kcal=371, protein_g=13, carbs_g=74, fat_g=2, raw=True
    )  # fmt: skip
    services.save_food("pasta (dry)", dry, estimate=True)
    items = [{"food": "pasta (dry)", "grams": 108, "cooked_grams": 270, "dish": "S&B pasta"}]
    run(
        enqueue, "108g dry pasta", route("meals"), use("log_meal", meal="dinner", items=items),
        "Logged.", "OK",
    )  # fmt: skip
    saved = Meal.objects.get()
    assert "[food: pasta (dry)]" in services.describe_meal(saved)
    copy = use("save_recipe", name="S&B pasta 2", from_meal=saved.pk, dish="S&B pasta")
    run(enqueue, "save that as a recipe", route("meals"), copy, "Saved.")
    ingredient = Food.objects.get(name="S&B pasta 2").ingredients.get()
    assert (ingredient.food.name, ingredient.grams) == ("pasta (dry)", 108)


def test_a_food_logged_twice_can_be_taken_out_once(enqueue):
    from trackers.meals import services

    run(enqueue, "300g soup", route("meals"), meal(), meal(), "Logged.", "OK")
    services.remove_item(Meal.objects.get(), "Soup")
    assert Meal.objects.get().items.count() == 1


def test_a_check_that_only_looks_keeps_the_earlier_reply(enqueue):
    look = use("find_meals", days=1)
    ticks = "Soup \u2713 Everything matches. OK."
    entry, _ = run(enqueue, "300g soup", route("meals"), meal(), "Logged your soup.", look, ticks)
    assert entry.jobs.get(kind="task").result == "Logged your soup."
