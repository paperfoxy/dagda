"""Data for the exercise page: the week drum, the week's readouts and recent records.

WIP mock: options A, B and C are picked with ?v= while Ben chooses a layout.
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta

from django.urls import reverse
from django.utils import timezone

from trackers.exercise import records
from trackers.exercise.calories import annotate_workout, is_cardio
from trackers.exercise.models import ExerciseType, Set, Workout
from trackers.meals.views import GAUGE_SEGMENTS, seven_seg

WEEK_SIDE = 3  # weeks shown either side of the selected one on the drum
HEATMAP_WEEKS = 12
# Weekly goals for option C's gauges. These would move to Settings.
GOALS = {"sessions": 4, "minutes": 150, "sets": 60, "km": 15}


def week_start(d: date) -> date:
    return d - timedelta(days=d.weekday())


def _bounds(first: date, last: date):
    tz = timezone.get_current_timezone()
    return (
        timezone.make_aware(datetime.combine(first, time.min), tz),
        timezone.make_aware(datetime.combine(last + timedelta(days=1), time.min), tz),
    )


def _is_cardio_block(we) -> bool:
    """Cardio when its sets record distance or time and no weight; the name decides
    only when there are no sets. (calories.is_cardio alone reads "Seated Row" as rowing.)"""
    sets = list(we.sets.all())
    if sets:
        return any(s.distance_m or s.duration_s for s in sets) and not any(s.weight_kg for s in sets)
    return is_cardio(we.exercise)


def workout_kind(workout: Workout) -> str:
    cardio = [_is_cardio_block(we) for we in workout.exercises.all()]
    if cardio and all(cardio):
        return "cardio"
    if any(cardio):
        return "mixed"
    return "strength"


def minutes(workout: Workout) -> int:
    if workout.duration_seconds:
        return round(workout.duration_seconds / 60)
    return 0


def km(workout: Workout) -> float:
    return sum(
        (s.distance_m or 0) for we in workout.exercises.all() for s in we.sets.all()
    ) / 1000


def working_sets(workout: Workout) -> int:
    return sum(we.set_count() for we in workout.exercises.all())


def week_workouts(start: date, weight) -> list[Workout]:
    lo, hi = _bounds(start, start + timedelta(days=6))
    workouts = list(
        Workout.objects.filter(started_at__gte=lo, started_at__lt=hi)
        .prefetch_related("exercises__exercise", "exercises__sets")
        .order_by("-started_at")
    )
    for w in workouts:
        annotate_workout(w, weight)
        w.kind = workout_kind(w)
        w.minutes = minutes(w)
        w.km = km(w)
        w.sets_n = working_sets(w)
        w.local = timezone.localtime(w.started_at)
        w.clock_digits = seven_seg(int(w.local.strftime("%H%M")), 4)
        w.day_digits = seven_seg(w.local.day, 2)
        w.stats = [
            {"key": "min", "label": "min", "value": w.minutes, "digits": seven_seg(w.minutes, 3)},
            {"key": "kcal", "label": "kcal", "value": round(w.kcal or 0), "digits": seven_seg(round(w.kcal or 0), 3)},
            {"key": "sets", "label": "km" if w.kind == "cardio" else "sets",
             "value": w.km if w.kind == "cardio" else w.sets_n,
             "digits": seven_seg(round(w.km) if w.kind == "cardio" else w.sets_n, 3)},
        ]
        # Per exercise: working sets as segments, for option C's mini bars.
        for we in w.exercises.all():
            we.best = we.best_set()
            we.n = we.set_count()
            we.segs = range(min(we.n, 8))
    return workouts


def totals(workouts: list[Workout]) -> dict:
    return {
        "sessions": len(workouts),
        "minutes": sum(w.minutes for w in workouts),
        "kcal": round(sum(w.kcal or 0 for w in workouts)),
        "sets": sum(w.sets_n for w in workouts),
        "km": sum(w.km for w in workouts),
    }


def counters(t: dict) -> list[dict]:
    rows = [("sessions", "sess", t["sessions"], 2), ("minutes", "min", t["minutes"], 3),
            ("kcal", "kcal", t["kcal"], 4), ("sets", "sets", t["sets"], 3)]
    return [{"key": k, "label": label, "digits": seven_seg(v, w)} for k, label, v, w in rows]


def week_days(start: date, workouts: list[Workout], today: date) -> list[dict]:
    days = []
    for i in range(7):
        d = start + timedelta(days=i)
        on_day = [w for w in reversed(workouts) if w.local.date() == d]
        days.append({"date": d, "today": d == today, "workouts": on_day,
                     "minutes": sum(w.minutes for w in on_day)})
    top = max([60] + [d["minutes"] for d in days])
    for d in days:
        for w in d["workouts"]:
            w.bar = round(w.minutes * 100 / top)
    return days


def week_strip(selected: date, today: date) -> list[dict]:
    this_week = week_start(today)
    first = selected - timedelta(weeks=WEEK_SIDE)
    lo, hi = _bounds(first, selected + timedelta(weeks=WEEK_SIDE, days=6))
    filled = {week_start(timezone.localtime(t).date()) for t in
              Workout.objects.filter(started_at__gte=lo, started_at__lt=hi).values_list("started_at", flat=True)}
    out = []
    for i in range(WEEK_SIDE * 2 + 1):
        s = first + timedelta(weeks=i)
        out.append({"start": s, "end": s + timedelta(days=6), "num": s.isocalendar()[1],
                    "selected": s == selected, "today": s == this_week, "filled": s in filled,
                    "future": s > this_week, "url": reverse("exercise:workout_list") + f"?week={s.isoformat()}"})
    return out


def heatmap(today: date) -> list[list[dict]]:
    """Option B: the last 12 weeks, one column per week, Monday at the top."""
    first = week_start(today) - timedelta(weeks=HEATMAP_WEEKS - 1)
    lo, hi = _bounds(first, week_start(today) + timedelta(days=6))
    by_day: dict[date, list] = {}
    for w in Workout.objects.filter(started_at__gte=lo, started_at__lt=hi).prefetch_related("exercises__exercise", "exercises__sets"):
        by_day.setdefault(timezone.localtime(w.started_at).date(), []).append(workout_kind(w))
    weeks = []
    for c in range(HEATMAP_WEEKS):
        col = []
        for r in range(7):
            d = first + timedelta(weeks=c, days=r)
            kinds = by_day.get(d, [])
            kind = kinds[0] if len(set(kinds)) == 1 else ("mixed" if kinds else "")
            col.append({"date": d, "kind": kind, "future": d > today, "today": d == today})
        weeks.append({"start": first + timedelta(weeks=c), "days": col})
    return weeks


def bar_gauges(t: dict) -> list[dict]:
    """Option C: the meals gauges, measured against weekly goals."""
    rows = [("sessions", "sessions", t["sessions"], 2), ("minutes", "minutes", t["minutes"], 3),
            ("sets", "sets", t["sets"], 3), ("km", "km", round(t["km"]), 3)]
    out = []
    for key, label, value, width in rows:
        target = GOALS[key]
        top = max(value, target)
        mark = target / top
        filled = value / top * GAUGE_SEGMENTS
        segs = []
        for n in range(GAUGE_SEGMENTS - 1, -1, -1):
            fill = min(1.0, max(0.0, filled - n))
            segs.append({"fill": round(fill * 100), "lit": fill > 0, "over": False})
        out.append({"key": key, "label": label, "value": value, "unit": "", "target": target,
                    "percent": round(value * 100 / target), "segments": segs,
                    "ticks": [{"label": round(target / 2), "pos": round(mark * 50, 2)},
                              {"label": target, "pos": round(mark * 100, 2)}],
                    "digits": seven_seg(value, width)})
    return out


def recent_records(days: int = 30, limit: int = 6) -> list[dict]:
    since = timezone.now() - timedelta(days=days)
    exercises = ExerciseType.objects.filter(uses__workout__started_at__gte=since).distinct()
    found = []
    for ex in exercises:
        for session in records.history(ex):
            if session.workout.started_at >= since and session.records:
                label = session.records[0]
                found.append({"exercise": ex, "label": label, "workout": session.workout,
                              "value": session.best.summary() if session.best else "",
                              "e1rm": session.e1rm})
    found.sort(key=lambda r: r["workout"].started_at, reverse=True)
    return found[:limit]


def top_exercises(limit: int = 8):
    from django.db.models import Count, Max
    return (ExerciseType.objects.annotate(sessions=Count("uses__workout", distinct=True),
                                          last=Max("uses__workout__started_at"))
            .filter(sessions__gt=0).order_by("-last")[:limit])
