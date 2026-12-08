"""Review 5, round 2 (Ben ticked everything, 8 Dec): gym ticks on Dagda days, a released
"other workout" asked about again, unused categories not offered, same-title events filed
quietly (Q1), a default category per read-only calendar (Q2), merge and delete (Q3), and
undo for changes as well as additions (Q4)."""

from datetime import date, datetime, timedelta

import pytest
from django.urls import reverse
from django.utils import timezone

from agent import prompts
from agent.contract import ToolContext
from journal import queue
from journal.models import Entry, Job, Revision
from trackers.activity.models import Activity, UnknownSession
from trackers.calendar import categories, feeds, services, sorting
from trackers.calendar.models import Calendar, Category, Event
from trackers.calendar.tracker import CalendarTracker
from trackers.exercise import watch
from trackers.exercise.models import ExerciseType, Set, WatchSession, Workout, WorkoutExercise
from trackers.exercise.tracker import ExerciseTracker
from trackers.meals.models import Food, Meal, MealItem
from trackers.meals.tracker import MealsTracker
from trackers.steps.models import StepDay
from trackers.steps.tracker import StepsTracker

pytestmark = pytest.mark.django_db
TZ = timezone.get_current_timezone


def _entry(text):
    entry = Entry.objects.create(text=text)
    job = Job.objects.create(
        entry=entry, kind=Job.Kind.TASK, tracker="x", started_at=timezone.now()
    )
    return entry, job


def _call(tracker, name, entry, job, **arguments):
    job.tracker = tracker.slug
    job.save(update_fields=["tracker"])
    ctx = ToolContext(now=timezone.now(), entry=entry, job=job)
    tool = next(t for t in tracker.tools() if t.name == name)
    result = tool.handler(ctx, tool.args.model_validate(arguments))
    assert result.ok, result.message
    tracker.claim_records(entry, job)
    return result


def _event(title, cat=None, days=2, cal=None, **kw):
    start = timezone.now().replace(microsecond=0) + timedelta(days=days)
    return Event.objects.create(calendar=cal or Calendar.default(), title=title, start=start,
                                end=start + timedelta(hours=1), category=cat, **kw)  # fmt: skip


# -- B9 ------------------------------------------------------------------------------------


def test_a_late_workout_ticks_the_day_it_started():
    mon = date(2026, 12, 7)
    gym, _ = categories.get_or_make("Gym")
    start = datetime(2026, 12, 7, 18, 0, tzinfo=TZ())
    Event.objects.create(calendar=Calendar.default(), title="Gym", start=start,
                         end=start + timedelta(hours=1), category=gym)  # fmt: skip
    Workout.objects.create(started_at=datetime(2026, 12, 8, 0, 30, tzinfo=TZ()))
    found = services.gym_days(mon, mon + timedelta(days=1), today=date(2026, 12, 9))
    assert found[mon].state == "done"
    assert found[mon + timedelta(days=1)].state == ""


# -- B10 -----------------------------------------------------------------------------------


def test_deleting_a_workout_sends_its_weights_back_to_the_question():
    start = timezone.now() - timedelta(hours=2)
    w = Workout.objects.create(started_at=start, duration_seconds=3600)
    WatchSession.objects.create(external_key="hc:1", kind=watch.OTHER_AT_GYM, started_at=start,
                                ended_at=start + timedelta(minutes=40), workout=w)  # fmt: skip
    WatchSession.objects.create(external_key="hc:2", kind="indoor bike ride", started_at=start,
                                ended_at=start + timedelta(minutes=20), workout=w)  # fmt: skip
    w.delete()
    assert not Activity.objects.filter(kind="weights").exists()
    assert Activity.objects.filter(kind="bike ride").exists()
    unknown = UnknownSession.objects.get(external_key="hc:1")
    assert not unknown.done and unknown.asked_id is None


# -- B11, P5, P6 ---------------------------------------------------------------------------


def test_a_category_never_used_is_not_offered():
    categories.get_or_make("Typo")
    work, _ = categories.get_or_make("Work")
    _event("Standup", work)
    assert [c.name for c in categories.top()] == ["Work"]


def test_recipes_only_in_meals_rules_and_update_fields_explained():
    assert "recipe" not in prompts.task_system(name="Sleep", mode="change", guidance="")
    schema = next(t for t in CalendarTracker().tools() if t.name == "update_event").args
    fields = schema.model_fields
    assert all(fields[n].description for n in ("title", "all_day", "location"))


# -- Q1 ------------------------------------------------------------------------------------


def test_a_known_title_is_filed_without_brigit():
    sport, _ = categories.get_or_make("Sport")
    friends, _ = categories.get_or_make("Friends")
    old = _event("Football", sport, days=-7)
    old.also.set([friends])
    new = _event("football ", days=7, source=Event.Source.PHONE)
    other = _event("Dentist", days=8, source=Event.Source.PHONE)
    sent = sorting.queue()
    new.refresh_from_db()
    assert new.category == sport and list(new.also.all()) == [friends]
    assert sent == 1  # only the dentist went to brigit
    other.refresh_from_db()
    assert other.category_job is not None


# -- Q2 ------------------------------------------------------------------------------------


def test_a_read_only_calendar_files_its_events(logged_in):
    cal = Calendar.objects.create(name="Work rota", feed_url="https://x/rota.ics", writable=False)
    e = _event("Late shift", cal=cal, source=Event.Source.FEED)
    r = logged_in.post(reverse("calendar:feed_category", args=[cal.pk]), {"category": "work"})
    assert r.status_code == 302
    cal.refresh_from_db()
    e.refresh_from_db()
    assert cal.default_category.name == "Work" and e.category == cal.default_category
    assert not sorting.waiting().exists()


def test_a_feed_refresh_files_new_events(monkeypatch):
    work, _ = categories.get_or_make("Work")
    cal = Calendar.objects.create(name="Rota", feed_url="https://x/r.ics", writable=False,
                                  default_category=work)  # fmt: skip
    ics = ("BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//x//EN\r\nBEGIN:VEVENT\r\nUID:a1\r\n"
           "DTSTAMP:20261207T100000Z\r\nDTSTART:20261210T090000Z\r\nDTEND:20261210T170000Z\r\n"
           "SUMMARY:Early shift\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n")  # fmt: skip
    monkeypatch.setattr(feeds, "fetch", lambda url: ics)
    assert feeds.refresh(cal) == 1
    assert Event.objects.get(title="Early shift").category == work


# -- Q3 ------------------------------------------------------------------------------------


def test_merge_and_delete_categories(logged_in):
    gigs, _ = categories.get_or_make("Gigs")
    music, _ = categories.get_or_make("Music")
    work, _ = categories.get_or_make("Work")
    a = _event("Concert", gigs)
    b = _event("Rehearsal", work)
    b.also.set([gigs])
    c = _event("Office", work)
    post = {}
    for cat in (gigs, music, work):
        post[f"name-{cat.pk}"] = cat.name
        post[f"hue-{cat.pk}"] = cat.hue
    page = logged_in.get(reverse("calendar:categories")).content.decode()
    assert "Merge into Music" in page and "Delete (its events go Uncategorised)" in page
    post[f"fate-{gigs.pk}"] = str(music.pk)
    post[f"fate-{work.pk}"] = "delete"
    logged_in.post(reverse("calendar:categories"), post)
    assert set(Category.objects.values_list("name", flat=True)) == {"Music"}
    a.refresh_from_db(), b.refresh_from_db(), c.refresh_from_db()
    assert a.category == music
    assert b.category == music and not b.also.exists()  # Work went, Music (was Gigs) leads
    assert c.category is None and c.category_left


# -- Q4: undo for changes -----------------------------------------------------------------


def test_undo_puts_a_moved_event_back():
    e = _event("Dentist", days=3)
    before = (e.start, e.end)
    entry, job = _entry("dentist moved to 4pm")
    _call(CalendarTracker(), "update_event", entry, job, event_id=e.pk, start_time="16:00")
    e.refresh_from_db()
    assert timezone.localtime(e.start).hour == 16
    records = dict((t.slug, r) for t, r in queue.entry_records(entry))
    assert any(r.label.startswith("Changed: ") for r in records["calendar"])
    queue.undo(entry)
    e.refresh_from_db()
    assert (e.start, e.end) == before
    assert not Revision.objects.exists()


def test_undo_brings_back_a_deleted_workout_with_its_sets():
    bench = ExerciseType.objects.create(name="Bench Press")
    w = Workout.objects.create(started_at=timezone.now() - timedelta(days=2))
    we = WorkoutExercise.objects.create(workout=w, exercise=bench)
    Set.objects.create(workout_exercise=we, reps=8, weight_kg=60)
    entry, job = _entry("delete that workout")
    _call(ExerciseTracker(), "delete_workout", entry, job, workout_id=w.pk)
    assert not Workout.objects.exists()
    queue.undo(entry)
    assert Workout.objects.filter(pk=w.pk).exists()
    assert Set.objects.get(workout_exercise__workout=w).weight_kg == 60


def test_stopping_a_correction_restores_the_old_sets():
    bench = ExerciseType.objects.create(name="Bench Press")
    w = Workout.objects.create(started_at=timezone.now() - timedelta(days=2))
    we = WorkoutExercise.objects.create(workout=w, exercise=bench)
    Set.objects.create(workout_exercise=we, reps=8, weight_kg=60)
    entry, job = _entry("bench was 70 not 60, 8 reps")
    _call(ExerciseTracker(), "replace_sets", entry, job, workout_id=w.pk,
          exercise={"name": "Bench Press", "sets": [{"reps": 8, "weight_kg": 70}]})  # fmt: skip
    assert list(Set.objects.values_list("weight_kg", flat=True)) == [70]
    queue.undo(entry)
    assert list(Set.objects.values_list("weight_kg", flat=True)) == [60]
    assert Workout.objects.filter(pk=w.pk).exists()


def test_undo_brings_back_a_deleted_meal():
    oats = Food.objects.create(name="Oats", kcal=380)
    meal = Meal.objects.create(date=date(2026, 12, 6), meal_type="breakfast")
    MealItem.objects.create(meal=meal, food=oats, grams=50)
    entry, job = _entry("delete saturday's breakfast")
    _call(MealsTracker(), "delete_meal", entry, job, meal_id=meal.pk)
    assert not Meal.objects.exists()
    queue.undo(entry)
    assert MealItem.objects.get(meal_id=meal.pk).grams == 50


def test_a_replaced_step_total_comes_back():
    entry0, _ = _entry("8000 steps on saturday")
    StepDay.objects.create(day=date(2026, 12, 5), count=8000, source=StepDay.Source.TYPED,
                           source_entry=entry0)  # fmt: skip
    entry, job = _entry("actually 9000 steps on 2026-12-05")
    _call(StepsTracker(), "log_steps", entry, job, count=9000, date="2026-12-05")
    assert StepDay.objects.get().count == 9000
    queue.undo(entry)
    assert StepDay.objects.get().count == 8000
