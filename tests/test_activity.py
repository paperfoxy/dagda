from datetime import datetime, time, timedelta

import pytest
from django.urls import reverse
from django.utils import timezone

from agent.contract import ToolContext
from dagda import days
from journal.models import Entry
from trackers.activity import calories, services
from trackers.activity.models import Activity
from trackers.activity.tracker import ActivityTracker
from trackers.weight.models import WeighIn

pytestmark = pytest.mark.django_db

NOW = datetime(2026, 12, 5, 17, 0)


def _ctx(text="walked 45 minutes, 3.2 km"):
    entry = Entry.objects.create(text=text)
    Entry.objects.filter(pk=entry.pk).update(created_at=timezone.make_aware(NOW))
    entry.refresh_from_db()
    return ToolContext(now=timezone.make_aware(NOW), entry=entry)


def _run(name, ctx=None, **arguments):
    tool = next(t for t in ActivityTracker().tools() if t.name == name)
    return tool.handler(ctx or _ctx(), tool.args.model_validate(arguments))


def test_start_is_worked_back_from_when_it_was_typed():
    result = _run("log_activity", kind="Walk", duration_minutes=45, distance_km=3.2)
    assert result.ok, result.message
    a = Activity.objects.get()
    assert a.kind == "walk"
    assert timezone.localtime(a.started_at).strftime("%H:%M") == "16:15"
    assert a.duration_s == 45 * 60 and a.distance_m == 3200
    assert a.pace == "14:04 /km"


def test_a_given_start_time_wins():
    _run("log_activity", kind="hike", duration_minutes=120, start_time="10:30", date="today")
    assert timezone.localtime(Activity.objects.get().started_at).strftime("%H:%M") == "10:30"


def test_no_numbers_means_ask_first():
    result = _run("log_activity", _ctx("went for a walk"), kind="walk", duration_minutes=30)
    assert not result.ok and "ask_user" in result.message
    assert not Activity.objects.exists()


def test_effort_must_be_a_known_word():
    with pytest.raises(ValueError):
        _run("log_activity", kind="run", duration_minutes=30, effort="brutal")


def test_find_update_delete_and_undo():
    ctx = _ctx()
    _run("log_activity", ctx, kind="bike ride", duration_minutes=60, distance_km=20)
    found = _run("find_activities", kind="ride")
    a = Activity.objects.get()
    assert f"[id {a.pk}]" in found.data["activities"][0]
    assert a.pace == "20.0 km/h"
    _run("update_activity", activity_id=a.pk, distance_km=0, effort="hard")
    a.refresh_from_db()
    assert a.distance_m is None and a.effort == "hard"
    assert ActivityTracker().entry_records(ctx.entry)[0].url == a.get_absolute_url()
    assert services.undo_entry(ctx.entry) == 1
    assert not Activity.objects.exists()


def test_kcal_uses_speed_then_effort():
    walk = Activity(kind="walk", duration_s=3600, distance_m=4800)
    assert round(calories.kcal(walk, 80)) == round(3.5 * 80)
    football = Activity(kind="bubble football", duration_s=3600, effort="hard")
    assert round(calories.kcal(football, 80)) == round(7.0 * 1.25 * 80)
    assert calories.kcal(Activity(kind="climbing", duration_s=3600), None) is None


def test_routing_keeps_gym_and_out_and_about_apart():
    from trackers.exercise.tracker import ExerciseTracker

    assert "gym" in ExerciseTracker().description.lower()
    assert "home included" in ExerciseTracker().description
    assert "at the gym goes here, whatever it is" in ExerciseTracker().analyse_hint
    assert "never sets and reps or weights, even at home" in ActivityTracker().description


def test_pages(logged_in, user):
    WeighIn.objects.create(user=user, measured_at=timezone.now(), weight_kg=80)
    a = Activity.objects.create(
        kind="hike", started_at=timezone.now(), duration_s=7200, distance_m=9000
    )
    assert "Hike" in logged_in.get(reverse("activity:activity_list")).content.decode()
    page = logged_in.get(a.get_absolute_url()).content.decode()
    assert "Change this activity" in page and "kcal" in page
    edit = reverse("activity:activity_edit", args=[a.pk])
    response = logged_in.post(
        edit,
        {
            "kind": "Hill walk",
            "date": "2026-12-05",
            "time": "09:00",
            "duration_minutes": 90,
            "distance_km": "7.5",
            "effort": "moderate",
            "notes": "",
        },
    )
    assert response.status_code == 302
    a.refresh_from_db()
    assert a.kind == "hill walk" and a.duration_s == 5400 and a.distance_m == 7500
    logged_in.post(reverse("activity:activity_delete", args=[a.pk]))
    assert not Activity.objects.exists()


def _at(days_ago, hour=11, **kw):
    from dagda import days

    d = days.today() - timedelta(days=days_ago)
    return Activity.objects.create(started_at=days.at_on(d, time(hour, 0)), **kw)


def test_family_groups_kinds():
    from trackers.activity.page import family

    assert family("hill walk") == "walk"
    assert family("bubble football") == "sport"
    assert family("bouldering") == "climb"
    assert family("kayaking") == "other"


def test_streak_runs_back_from_today_or_yesterday():
    from dagda import days
    from trackers.activity.page import streak

    for back in (1, 2, 3, 5):
        _at(back, kind="walk", duration_s=1800)
    assert streak(days.today()) == 3  # yesterday, 2 and 3 days ago; today not yet
    _at(0, kind="walk", duration_s=1800)
    assert streak(days.today()) == 4


def test_week_stats_compare_with_last_week():
    from dagda import days
    from trackers.activity import page

    monday = page.week_start(days.today())
    Activity.objects.create(
        kind="walk", started_at=days.at_on(monday, time(12, 0)), duration_s=3600
    )
    Activity.objects.create(
        kind="ride", started_at=days.at_on(monday - timedelta(days=3), time(12, 0)), duration_s=1200
    )
    stats = {s["key"]: s for s in page.week_stats(monday, days.today())}
    assert stats["minutes"]["value"] == 60
    assert stats["delta"]["value"] == "+40" and stats["delta"]["cls"] == "up"


def test_out_and_about_page(logged_in):
    _at(0, kind="hike", duration_s=7200, distance_m=9000, notes="Up Kinder Scout")
    _at(20, kind="run", duration_s=1500, distance_m=5000)
    html = logged_in.get(reverse("activity:activity_list")).content.decode()
    assert "Up Kinder Scout" in html and "fam-hike" in html
    assert "Personal bests" in html and "5:00 /km" in html  # fastest run pace
    assert "Every activity" in html
    old = logged_in.get(reverse("activity:activity_list") + "?week=2000-01-03").content.decode()
    assert "Nothing that week" in old
    table = logged_in.get(reverse("activity:activity_all")).content.decode()
    assert "Hike" in table and "Run" in table


# Learned pace (Ben, 5 Dec) ---------------------------------------------------------


def _walks(*paces_min_per_km):
    for i, p in enumerate(paces_min_per_km):
        _at(i + 1, kind="walk", distance_m=4000, duration_s=round(p * 4 * 60))


def test_usual_pace_is_the_median_of_recent_measured_ones():
    from trackers.activity import pace

    assert pace.usual_pace("walk").learned_from == 0  # typical pace until there are a few
    _walks(10, 11, 12, 30)
    _at(0, kind="walk", distance_m=9000, duration_s=600, distance_estimated=True)  # ignored
    p = pace.usual_pace("stroll by the river")
    assert p.learned_from == 4 and p.text() == "11:30 /km"
    assert pace.usual_pace("bubble football") is None


def test_only_a_distance_gets_a_time_from_your_pace():
    _walks(10, 10, 10)
    result = _run("log_activity", _ctx("walked 3 km"), kind="walk", distance_km=3)
    assert result.ok and "time estimated from your usual pace" in result.message
    a = Activity.objects.latest("created_at")
    assert a.duration_s == 30 * 60 and a.duration_estimated and not a.distance_estimated
    assert "~30 min" in services.describe(a)


def test_only_a_time_gets_a_distance_from_your_pace():
    result = _run("log_activity", _ctx("ran for 30 minutes"), kind="run", duration_minutes=30)
    assert result.ok and "typical pace" in result.message  # nothing learned yet: 6:00 /km
    a = Activity.objects.get()
    assert a.distance_m == 5000 and a.distance_estimated


def test_unpaced_kinds_still_need_a_length():
    result = _run("log_activity", _ctx("climbed 5 routes"), kind="climbing", distance_km=1)
    assert not result.ok and "how long" in result.message


def test_correcting_the_measured_value_redoes_the_estimate():
    _walks(10, 10, 10)
    _run("log_activity", _ctx("walked 3 km"), kind="walk", distance_km=3)
    a = Activity.objects.latest("created_at")
    _run("update_activity", activity_id=a.pk, distance_km=5)
    a.refresh_from_db()
    assert a.distance_m == 5000 and a.duration_s == 50 * 60 and a.duration_estimated
    _run("update_activity", activity_id=a.pk, duration_minutes=40)
    a.refresh_from_db()
    assert a.duration_s == 2400 and not a.estimated


def test_estimates_never_count_as_bests():
    from trackers.activity.page import bests

    _at(1, kind="run", distance_m=5000, duration_s=1500)
    _at(2, kind="run", distance_m=42000, duration_s=1800, distance_estimated=True)
    row = next(b for b in bests() if b["fam"] == "run")
    assert row["far"].distance_m == 5000 and row["fast"].distance_m == 5000


def test_detail_page_uses_the_two_thirds_layout(client, django_user_model):
    client.force_login(django_user_model.objects.create_user("ben", password="x"))
    _walks(10, 10, 10)
    a = _at(0, kind="walk", distance_m=3000, duration_s=1500)
    html = client.get(a.get_absolute_url()).content.decode()
    assert "split-layout" in html and "split-side" in html
    assert "Change this activity" in html and "Your walks bests" in html
    assert "faster" in html  # 8:20 /km against a usual 10:00 /km


def test_activity_page_shows_rings_and_combined_heatmap(client, django_user_model):
    user = django_user_model.objects.create_user("ben", password="pw")
    client.force_login(user)
    page = client.get(reverse("activity_overview")).content.decode()
    assert "av-hm av-hm-c" in page
    assert "rv rv-b1" in page and "rv-week" in page
    # No mock switches left on the page.
    assert "hm=" not in page and "rv=" not in page
    assert "{#" not in page  # no template comment leaking


def test_menu_lists_the_activity_page(client, django_user_model):
    user = django_user_model.objects.create_user("ben", password="pw")
    client.force_login(user)
    page = client.get(reverse("dashboard")).content.decode()
    assert reverse("activity_overview") in page


def test_rings_shift_hue_on_each_lap_past_the_goal():
    from trackers.activity import overview

    assert overview.lap_colour("active", 0) == overview.RING_BASE["active"]
    one, two = overview.lap_colour("active", 1), overview.lap_colour("active", 2)
    assert len({overview.RING_BASE["active"], one, two}) == 3
    ring = overview._ring("active", 75, 30)  # 2.5 laps of a 30 minute goal
    assert all(s["on"] for s in ring["segs"])
    assert {s["lv"] for s in ring["segs"]} == {1, 2}
    assert ring["value"] == 75 and ring["full"]


def test_steps_stay_empty_until_health_connect():
    from trackers.activity import overview

    today = days.today()
    rings = overview.day_rings(today - timedelta(days=today.weekday()), today, None)
    assert all(d["vals"]["steps"] is None for d in rings)


def test_activity_goals_are_set_in_settings(client, django_user_model):
    from journal.models import Profile, activity_goals
    from trackers.activity import overview
    from trackers.exercise import page as gym_page

    assert activity_goals() == {"steps": 10000, "active": 30, "kcal": 500, "gym": 4}
    user = django_user_model.objects.create_user("ben", password="pass")
    client.force_login(user)
    html = client.get("/settings/").content.decode()
    assert 'id="st-goals"' in html and 'name="gym_visits_goal" value="4"' in html
    assert "{#" not in html
    client.post(
        "/settings/",
        {
            "steps_goal": 8000,
            "active_min_goal": 45,
            "kcal_burned_goal": 600,
            "gym_visits_goal": 3,
            "theme": Profile.objects.get(user=user).theme,
        },
    )
    assert activity_goals(user) == {"steps": 8000, "active": 45, "kcal": 600, "gym": 3}
    today = days.today()
    monday = today - timedelta(days=today.weekday())
    ring = overview.day_rings(monday, today, None)[today.weekday()]
    assert [r["goal_label"] for r in ring["rings"]] == ["8k", "45", "600"]
    if today != monday:  # goals are dated: earlier days keep the goal they had
        ring = overview.day_rings(monday, today, None)[0]
        assert [r["goal_label"] for r in ring["rings"]] == ["10k", "30", "500"]
    assert len(gym_page.gym_tracker(today)["lamps"]) == 3


def test_this_week_panel_splits_by_gym_split_and_out_kind(client, django_user_model):
    from trackers.activity import overview

    user = django_user_model.objects.create_user("ben", password="pw")
    client.force_login(user)
    today = days.today()
    monday = today - timedelta(days=today.weekday())
    at = days.at_on(today, time(10, 0))
    Activity.objects.create(kind="walk", started_at=at, duration_s=40 * 60)
    split = overview.week_split(overview.day_rings(monday, today, None), monday)
    assert [p["cls"] for p in split["parts"]] == ["fam-walk"]
    day = split["days"][today.weekday()]
    assert day["min"] == 40 and day["stack"][0]["cls"] == "fam-walk"
    page = client.get(reverse("activity_overview")).content.decode()
    # The side third is the "Each day" card now (Ben, 7 Dec): no This week panel, no key.
    assert 'class="tw"' not in page and "db-card" in page and "db-key" not in page


def test_this_week_panel_draws_the_active_minutes_goal_line(client, django_user_model):
    from trackers.activity import overview

    user = django_user_model.objects.create_user("ben", password="pw")
    client.force_login(user)
    today = days.today()
    monday = today - timedelta(days=today.weekday())
    Activity.objects.create(
        kind="walk", started_at=days.at_on(today, time(10, 0)), duration_s=40 * 60
    )
    split = overview.week_split(overview.day_rings(monday, today, None), monday)
    goal = split["goal"]
    # The scale leaves room above the goal, so its line never sits on the window's top edge.
    assert 0 < split["goal_pc"] < 100
    assert split["days"][today.weekday()]["stack"][0]["pc"] == round(
        40 / max(60, round(goal * 1.15)) * 100
    )


def test_each_day_card_has_three_bars_per_day_and_no_goal_line(client, django_user_model):
    from trackers.activity import overview

    user = django_user_model.objects.create_user("ben", password="pw")
    client.force_login(user)
    today = days.today()
    monday = today - timedelta(days=today.weekday())
    Activity.objects.create(
        kind="walk", started_at=days.at_on(today, time(10, 0)), duration_s=40 * 60
    )
    rings = overview.day_rings(monday, today, None)
    bars = overview.day_bars(rings, overview.week_split(rings, monday))
    day = bars["days"][today.weekday()]
    assert [b["key"] for b in day["bars"]] == ["steps", "active", "kcal"]
    steps, active, kcal = day["bars"]
    assert steps["value"] is None and kcal["value"] is None  # no steps, no weigh-in
    # 40 min against a 30 min goal: past the goal, the track runs to 1.5x the goal.
    assert active["over"] and active["parts"][0]["cls"] == "fam-walk"
    assert active["parts"][0]["pc"] == round(40 / 45 * 100, 1)
    page = client.get(reverse("activity_overview")).content.decode()
    assert page.count('class="db-day') == 7 and "db-goal" not in page
    # Stat windows: no steps yet, and all of the week's minutes were out and about.
    assert bars["avg_steps"] is None and bars["gym_pc"] == 0 and bars["out_pc"] == 100
    assert "avg steps" in page and "100%" in page
