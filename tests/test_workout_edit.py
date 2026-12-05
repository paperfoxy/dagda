from datetime import date, datetime

import pytest
from django.urls import reverse
from django.utils import timezone

from trackers.exercise import services
from trackers.exercise.models import Set, Workout, WorkoutExercise

pytestmark = pytest.mark.django_db


def _workout():
    workout, _ = services.log_workout(
        day=date(2026, 12, 2),
        name="Legs",
        exercises=[
            ("Leg Press", [services.SetData(reps=15, weight_kg=100)] * 2),
            ("Leg Curl", [services.SetData(reps=12, weight_kg=50)]),
        ],
        now=timezone.make_aware(datetime(2026, 12, 2, 18, 0)),
    )
    return workout


def _post_data(workout, **overrides):
    data = {
        "name": workout.name,
        "notes": "",
        "date": "2026-12-02",
        "time": "18:00",
        "duration_minutes": "",
    }
    for we in workout.exercises.all():
        prefix = f"we{we.pk}"
        sets = list(we.sets.all())
        data.update(
            {
                f"{prefix}-TOTAL_FORMS": str(len(sets) + 1),
                f"{prefix}-INITIAL_FORMS": str(len(sets)),
                f"{prefix}-MIN_NUM_FORMS": "0",
                f"{prefix}-MAX_NUM_FORMS": "1000",
            }
        )
        for i, s in enumerate(sets):
            data.update(
                {
                    f"{prefix}-{i}-id": str(s.pk),
                    f"{prefix}-{i}-kind": s.kind,
                    f"{prefix}-{i}-reps": str(s.reps or ""),
                    f"{prefix}-{i}-weight_kg": str(s.weight_kg or ""),
                    f"{prefix}-{i}-distance_km": "",
                    f"{prefix}-{i}-duration_minutes": "",
                }
            )
        data[f"{prefix}-{len(sets)}-kind"] = "normal"
    data.update(overrides)
    return data


def test_edit_page_renders(logged_in):
    workout = _workout()
    html = logged_in.get(reverse("exercise:workout_edit", args=[workout.pk])).content.decode()
    assert "Leg Press" in html and "Remove Leg Press from this workout" in html
    detail = logged_in.get(workout.get_absolute_url()).content.decode()
    assert reverse("exercise:workout_edit", args=[workout.pk]) in detail


def test_edit_changes_header_sets_and_adds_one(logged_in):
    workout = _workout()
    press = workout.exercises.get(exercise__name="Leg Press")
    data = _post_data(
        workout,
        name="Leg Day",
        time="17:15",
        duration_minutes="50",
        **{
            f"we{press.pk}-0-weight_kg": "110",
            f"we{press.pk}-1-DELETE": "on",
            f"we{press.pk}-2-reps": "10",
            f"we{press.pk}-2-weight_kg": "120",
        },
    )
    response = logged_in.post(reverse("exercise:workout_edit", args=[workout.pk]), data)
    assert response.status_code == 302
    workout.refresh_from_db()
    assert workout.name == "Leg Day"
    assert workout.duration_seconds == 3000
    assert timezone.localtime(workout.started_at).strftime("%H:%M") == "17:15"
    sets = list(press.sets.order_by("order"))
    assert [(s.reps, s.weight_kg) for s in sets] == [(15, 110), (10, 120)]


def test_remove_exercise_and_empty_set_is_rejected(logged_in):
    workout = _workout()
    curl = workout.exercises.get(exercise__name="Leg Curl")
    press = workout.exercises.get(exercise__name="Leg Press")
    bad = _post_data(workout, **{f"we{press.pk}-0-reps": "", f"we{press.pk}-0-weight_kg": ""})
    response = logged_in.post(reverse("exercise:workout_edit", args=[workout.pk]), bad)
    assert response.status_code == 200
    assert "needs reps, weight" in response.content.decode()
    data = _post_data(workout)
    data["remove_exercise"] = str(curl.pk)
    logged_in.post(reverse("exercise:workout_edit", args=[workout.pk]), data)
    assert not WorkoutExercise.objects.filter(pk=curl.pk).exists()
    assert Set.objects.filter(workout_exercise=press).count() == 2


def test_removing_everything_deletes_workout(logged_in):
    workout = _workout()
    data = _post_data(workout)
    data["remove_exercise"] = [str(we.pk) for we in workout.exercises.all()]
    response = logged_in.post(reverse("exercise:workout_edit", args=[workout.pk]), data)
    assert response.url == reverse("exercise:workout_list")
    assert not Workout.objects.exists()


def test_delete_workout_confirms_first(logged_in):
    workout = _workout()
    url = reverse("exercise:workout_delete", args=[workout.pk])
    # No separate page: the workout page has a Delete key that flips to Confirm / Cancel.
    assert logged_in.get(url).url == workout.get_absolute_url()
    detail = logged_in.get(workout.get_absolute_url()).content.decode()
    assert f'action="{url}"' in detail and "data-confirm" in detail and "Confirm" in detail
    assert Workout.objects.exists()
    logged_in.post(url)
    assert not Workout.objects.exists()
    assert not Set.objects.exists()


def test_edit_and_delete_need_login(client):
    workout = _workout()
    for name in ("exercise:workout_edit", "exercise:workout_delete"):
        response = client.post(reverse(name, args=[workout.pk]))
        assert response.status_code == 302 and "/login/" in response.url
    assert Workout.objects.exists()
