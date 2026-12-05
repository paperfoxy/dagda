from datetime import date, datetime, timedelta

import pytest
from django.utils import timezone

from trackers.exercise import page
from trackers.exercise.models import ExerciseType, Set, Workout, WorkoutExercise

pytestmark = pytest.mark.django_db

TODAY = date(2026, 12, 4)  # a Friday
WEEK = date(2026, 11, 30)


def _at(d: date, hour: int = 18) -> datetime:
    return timezone.make_aware(datetime(d.year, d.month, d.day, hour, 0))


def _workout(d: date, name: str, lifts=(("Bench Press (Barbell)", 60, 8, 3),), run_km=None):
    w = Workout.objects.create(name=name, started_at=_at(d), duration_seconds=3600)
    order = 1
    for ex_name, kg, reps, sets in lifts:
        ex, _ = ExerciseType.objects.get_or_create(key=ex_name.lower(), defaults={"name": ex_name})
        we = WorkoutExercise.objects.create(workout=w, exercise=ex, order=order)
        Set.objects.create(
            workout_exercise=we, order=1, kind=Set.Kind.WARMUP, weight_kg=kg / 2, reps=10
        )
        for n in range(sets):
            Set.objects.create(workout_exercise=we, order=n + 2, weight_kg=kg, reps=reps)
        order += 1
    if run_km:
        ex, _ = ExerciseType.objects.get_or_create(key="running", defaults={"name": "Running"})
        we = WorkoutExercise.objects.create(workout=w, exercise=ex, order=order)
        Set.objects.create(workout_exercise=we, distance_m=run_km * 1000, duration_s=run_km * 330)
    return w


def _run(d: date, name="Morning run"):
    return _workout(d, name, lifts=(), run_km=5)


@pytest.mark.parametrize(
    ("name", "key"),
    [
        ("Push day", "push"),
        ("PULL", "pull"),
        ("Leg day", "legs"),
        ("Legs", "legs"),
        ("Morning run", "run"),
        ("Evening run", "run"),
        ("Arms and treadmill", "arms and treadmill"),
        ("", ""),
    ],
)
def test_category_key(name, key):
    assert page.category_key(name) == key


def test_names_used_more_than_three_times_get_a_colour():
    for i in range(4):
        _run(TODAY - timedelta(days=i))
    for i in range(3):
        _workout(TODAY - timedelta(days=i), "Arms")
    cats = page.categories()
    assert cats["run"]["slot"] == "x1"
    assert "arms" not in cats
    assert page.category_of(Workout.objects.filter(name="Arms").first(), cats)["slot"] == "general"
    assert cats["push"]["slot"] == "push"  # always coloured, even unused


def test_gym_tracker_counts_lifting_days_not_runs():
    _workout(WEEK, "Push")
    _workout(WEEK, "Pull")  # same day: one visit
    _workout(WEEK + timedelta(days=2), "Legs")
    _run(WEEK + timedelta(days=3))
    _workout(WEEK - timedelta(days=7), "Push")
    _workout(WEEK - timedelta(days=28), "Push")  # outside the 4 weeks
    gym = page.gym_tracker(WEEK)
    assert gym["visits"] == 2
    assert gym["left"] == 2
    assert gym["lamps"] == ["lit", "lit", "", ""]
    assert gym["total"] == 3


def test_days_since_each_split(monkeypatch):
    _workout(TODAY - timedelta(days=5), "Push day")
    _workout(TODAY - timedelta(days=2), "Pull day")
    _workout(TODAY + timedelta(days=1), "Legs")  # in the future: ignored
    since = {d["key"]: d["days"] for d in page.days_since(TODAY)}
    assert since == {"push": 5, "pull": 2, "legs": None}


def test_week_cards_and_volume():
    _workout(
        WEEK,
        "Push",
        lifts=(("Bench Press (Barbell)", 60, 8, 3), ("Triceps Pushdown (Cable)", 25, 12, 3)),
    )
    _workout(WEEK + timedelta(days=1), "Pull", lifts=(("Seated Row (Cable)", 50, 10, 4),))
    _run(WEEK + timedelta(days=2))
    workouts = page.week_workouts(WEEK, 80, page.categories())
    assert [w.name for w in workouts] == ["Morning run", "Pull", "Push"]
    run = workouts[0]
    assert run.stats[2] == {"key": "sets", "label": "km", "value": 5.0}
    push = workouts[2]
    assert push.cat["slot"] == "push"
    bench = push.exercises.all()[0]
    assert (bench.n, bench.warmups, bench.cardio) == (3, 1, False)
    volume = {v["muscle"]: v["sets"] for v in page.week_volume(workouts)}
    assert volume["chest"] == 3
    assert volume["triceps"] == 3
    assert volume["back"] == 4  # a seated row is a lift, not rowing
    assert volume["quads"] == 0


def test_records_need_more_than_three_sessions():
    now = timezone.localdate()
    for i, kg in enumerate([60, 62.5, 65, 67.5]):
        _workout(
            now - timedelta(days=20 - i * 5), "Push", lifts=(("Bench Press (Barbell)", kg, 8, 3),)
        )
    for i, kg in enumerate([10, 12]):
        _workout(now - timedelta(days=10 - i * 5), "Arms", lifts=(("Bicep Curl", kg, 10, 3),))
    names = {r["exercise"].name for r in page.recent_records()}
    assert names == {"Bench Press (Barbell)"}


def test_lift_progress_puts_main_lifts_first():
    now = timezone.localdate()
    for i in range(3):
        _workout(
            now - timedelta(weeks=i),
            "Push",
            lifts=(("Bicep Curl", 12, 10, 6), ("Bench Press (Barbell)", 60 + i, 8, 3)),
        )
    progress = page.lift_progress(now)
    assert [p["exercise"].name for p in progress][:2] == ["Bench Press (Barbell)", "Bicep Curl"]
    assert progress[0]["slot"] == "push"


def test_lift_progress_has_a_chart_for_every_stat_key():
    now = timezone.localdate()
    for i, (kg, reps) in enumerate([(70, 5), (65, 8), (60, 20)]):
        _workout(
            now - timedelta(weeks=2 - i), "Push", lifts=(("Bench Press (Barbell)", kg, reps, 3),)
        )
    (bench,) = page.lift_progress(now)
    charts = {c["key"]: c for c in bench["charts"]}
    assert list(charts) == [key for key, *_ in page.PROGRESS_STATS]
    assert charts["top"]["chart"]["now"] == "60" and charts["top"]["chart"]["down"]
    assert charts["volume"]["chart"]["now"] == "3,600"  # 60 kg x 20 reps x 3 sets
    assert charts["reps"]["chart"]["change"] == "+15"
    # 20 reps is past the e1RM cutoff, so the last week has no 1RM point.
    assert charts["e1rm"]["chart"]["now"] == "82.3"
    assert charts["e1rm"]["unit"] == "kg" and charts["reps"]["unit"] == "reps"


def test_lift_progress_needs_two_weeks_per_stat():
    now = timezone.localdate()
    _workout(now - timedelta(weeks=1), "Push", lifts=(("Bench Press (Barbell)", 60, 20, 3),))
    _workout(now, "Push", lifts=(("Bench Press (Barbell)", 60, 18, 3),))
    (bench,) = page.lift_progress(now)
    charts = {c["key"]: c["chart"] for c in bench["charts"]}
    assert charts["e1rm"] is None and charts["top"] is not None


def test_heatmap_and_strip():
    _workout(TODAY, "Push")
    _run(TODAY)
    weeks = page.heatmap(TODAY, WEEK, page.categories())
    assert len(weeks) == 12
    assert weeks[-1]["selected"]
    friday = weeks[-1]["days"][4]
    assert friday["today"] and len(friday["slots"]) == 2
    strip = page.week_strip(WEEK, TODAY)
    assert strip[3]["selected"] and strip[3]["filled"] and strip[3]["num"] == 49


def test_history_starts_at_the_selected_week_and_pages_back(monkeypatch):
    monkeypatch.setattr(page, "HISTORY_PAGE", 3)
    _workout(WEEK + timedelta(days=7), "Next week")  # after the selected week: not shown
    _workout(WEEK + timedelta(days=1), "Pull")
    _workout(WEEK, "Push")
    for n in range(1, 4):
        _workout(WEEK - timedelta(days=7 * n), f"Old {n}")
    cats = page.categories()
    first, cursor = page.history_page(WEEK, 80, cats)
    assert [w.name for w in first] == ["Pull", "Push", "Old 1"]
    assert [w.week_head for w in first] == [None, None, WEEK - timedelta(days=7)]
    rest, end = page.history_page(WEEK, 80, cats, cursor)
    assert [w.name for w in rest] == ["Old 2", "Old 3"]
    assert [w.week_head for w in rest] == [WEEK - timedelta(days=14), WEEK - timedelta(days=21)]
    assert end is None


def test_history_page_loads_through_htmx(client, django_user_model, monkeypatch):
    monkeypatch.setattr(page, "HISTORY_PAGE", 1)
    django_user_model.objects.create_user("ben", password="pass")
    client.login(username="ben", password="pass")
    _workout(WEEK, "Push")
    _workout(WEEK - timedelta(days=7), "Older push")
    html = client.get(f"/exercise/?week={WEEK}").content.decode()
    assert "Push" in html and "Older push" not in html
    more = html.split('hx-get="')[1].split('"')[0].replace("&amp;", "&")
    html = client.get(more).content.decode()
    assert "Older push" in html and "Week of 23 Nov" in html
    assert client.get("/exercise/workouts/history/").status_code == 400


def test_lamps_catch_fire_past_the_weekly_goal():
    for d in range(page.GYM_GOAL):
        _workout(WEEK + timedelta(days=d), "Push")
    assert page.gym_tracker(WEEK)["on_fire"] is False
    assert page.gym_tracker(WEEK)["lamps"] == ["lit"] * 4
    _workout(WEEK + timedelta(days=4), "Pull")
    gym = page.gym_tracker(WEEK)
    assert gym["on_fire"] is True and gym["lamps"] == ["fire", "lit", "lit", "lit"]
    _workout(WEEK + timedelta(days=5), "Legs")
    _workout(WEEK + timedelta(days=6), "Push")
    assert page.gym_tracker(WEEK)["lamps"] == ["fire", "fire", "fire", "lit"]


def test_workout_detail_compares_with_last_time(client, django_user_model):
    django_user_model.objects.create_user("ben", password="pass")
    client.login(username="ben", password="pass")
    _workout(WEEK - timedelta(days=7), "Push", lifts=(("Bench Press (Barbell)", 60, 8, 3),))
    w = _workout(WEEK, "Push", lifts=(("Bench Press (Barbell)", 65, 8, 3),))
    detail = page.workout_detail(w.pk, 80, page.categories())
    bench = detail.exercises.all()[0]
    assert [r["label"] for r in bench.rows] == ["W", "1", "2", "3"]
    assert bench.prev.best.summary() == "60 kg × 8"
    assert bench.delta == 6.3  # e1RM 82.3 vs 76.0
    assert detail.stats[-1] == {"key": "vol", "label": "kg lifted", "value": 1560}
    assert detail.records and detail.records[0]["exercise"].name == "Bench Press (Barbell)"
    html = client.get(w.get_absolute_url()).content.decode()
    assert "Last time" in html and "Records this session" in html and "+6.3 kg e1RM" in html


def test_exercises_list_groups_by_split_and_exercise_page_charts_sessions(
    client, django_user_model
):
    django_user_model.objects.create_user("ben", password="pass")
    client.login(username="ben", password="pass")
    for n, kg in enumerate((60, 62.5, 65)):
        _workout(
            WEEK - timedelta(days=7 * (2 - n)), "Push", lifts=(("Bench Press (Barbell)", kg, 8, 3),)
        )
    _workout(WEEK, "Legs", lifts=(("Squat (Barbell)", 80, 5, 3),))
    _run(WEEK + timedelta(days=1))
    groups = page.exercise_cards()
    assert [g["key"] for g in groups] == ["push", "legs", "cardio"]
    bench = groups[0]["exercises"][0]
    assert bench.muscle == "chest" and bench.spark.count(",") == 3
    html = client.get("/exercise/exercises/").content.decode()
    assert "Bench Press (Barbell)" in html and "Running" in html
    data = page.exercise_page(bench)
    assert [m["value"] for m in data["meters"]][:3] == [3, 82.3, 65]
    assert len(data["marks"]) == 2  # the 2nd and 3rd sessions set records
    html = client.get(f"/exercise/exercises/{bench.pk}/").content.decode()
    assert "Estimated 1RM" in html and "Personal records" in html
