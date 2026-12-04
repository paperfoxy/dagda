"""Data for the exercise page: the week drum, the 12-week heatmap, the gym tracker,
days since each split, the week's workout cards and recent records.

Workout categories come from the workout's name ("Push day", "Pull", "Legs").
Push, pull and legs always have a colour; any other name used more than 3 times
takes the next spare colour; the rest show as a general workout.
"""

from __future__ import annotations

import re
from collections import Counter
from datetime import date, datetime, time, timedelta

from django.db.models import Count, Max
from django.urls import reverse
from django.utils import timezone

from trackers.exercise import records
from trackers.exercise.calories import annotate_workout, is_cardio
from trackers.exercise.models import ExerciseType, Set, Workout
from trackers.meals.views import seven_seg

WEEK_SIDE = 3  # weeks shown either side of the selected one on the drum
HEATMAP_WEEKS = 12
GYM_GOAL = 4  # gym visits a week
GYM_WINDOW_WEEKS = 4  # "last 4 weeks" counts the selected week and the 3 before it
SPLITS = ("push", "pull", "legs")
SPARE_SLOTS = 3  # colours for other often-used names: x1, x2, x3
CATEGORY_MIN_USES = 4  # "more than 3 times"
MAX_PIPS = 8  # set pips on a card line
MAX_WARMUP_PIPS = 3
RECORD_DAYS = 30

_ALIASES = {"push": "push", "pull": "pull", "leg": "legs", "legs": "legs"}
_FILLER = re.compile(
    r"\b(day|workout|session|morning|evening|afternoon|lunchtime|lunch|early|late|night|quick|the|a)\b"
)
GENERAL = {"key": "general", "slot": "general", "label": "general"}


# Categories --------------------------------------------------------------------


def category_key(name: str) -> str:
    """ "Push day" -> "push", "Leg day" -> "legs", "Morning run" -> "run"."""
    words = re.sub(r"[^a-z ]", " ", _FILLER.sub(" ", (name or "").lower())).split()
    for word in words:
        if word in _ALIASES:
            return _ALIASES[word]
    return " ".join(words)


def categories() -> dict[str, dict]:
    """Every coloured category by key, with its colour slot and how often it's used."""
    counts = Counter(category_key(n) for n in Workout.objects.values_list("name", flat=True))
    out = {k: {"key": k, "slot": k, "label": k} for k in SPLITS}
    spare = 1
    for key, n in counts.most_common():
        if key in out or not key or n < CATEGORY_MIN_USES or spare > SPARE_SLOTS:
            continue
        out[key] = {"key": key, "slot": f"x{spare}", "label": key}
        spare += 1
    for key, cat in out.items():
        cat["uses"] = counts.get(key, 0)
    return out


def category_of(workout: Workout, cats: dict) -> dict:
    return cats.get(category_key(workout.name), GENERAL)


# Dates -------------------------------------------------------------------------


def week_start(d: date) -> date:
    return d - timedelta(days=d.weekday())


def _bounds(first: date, last: date) -> tuple[datetime, datetime]:
    """Aware datetimes from the start of `first` to the end of `last`."""
    tz = timezone.get_current_timezone()
    return (
        timezone.make_aware(datetime.combine(first, time.min), tz),
        timezone.make_aware(datetime.combine(last + timedelta(days=1), time.min), tz),
    )


def week_url(start: date) -> str:
    return reverse("exercise:workout_list") + f"?week={start.isoformat()}"


def _between(first: date, last: date):
    lo, hi = _bounds(first, last)
    return Workout.objects.filter(started_at__gte=lo, started_at__lt=hi)


# Lifting or cardio -----------------------------------------------------------------


def is_cardio_block(we) -> bool:
    """Cardio when its sets record distance or time and no weight or reps; the name
    decides only when there are no sets."""
    sets = list(we.sets.all())
    if sets:
        timed = any(s.distance_m or s.duration_s for s in sets)
        lifted = any(s.weight_kg or s.reps for s in sets)
        return timed and not lifted
    return is_cardio(we.exercise)


def is_gym_visit(workout: Workout) -> bool:
    """A workout with any lifted exercise. A run on its own isn't a gym visit."""
    return any(not is_cardio_block(we) for we in workout.exercises.all())


# Top card ------------------------------------------------------------------------


def week_strip(selected: date, today: date) -> list[dict]:
    this_week = week_start(today)
    first = selected - timedelta(weeks=WEEK_SIDE)
    last = selected + timedelta(weeks=WEEK_SIDE, days=6)
    filled = {
        week_start(timezone.localtime(at).date())
        for at in _between(first, last).values_list("started_at", flat=True)
    }
    out = []
    for i in range(WEEK_SIDE * 2 + 1):
        start = first + timedelta(weeks=i)
        out.append(
            {
                "start": start,
                "end": start + timedelta(days=6),
                "num": start.isocalendar()[1],
                "selected": start == selected,
                "today": start == this_week,
                "filled": start in filled,
                "url": week_url(start),
            }
        )
    return out


def heatmap(today: date, selected: date, cats: dict) -> list[dict]:
    """The 12 weeks up to this one, a column per week, Monday at the top. Each day
    takes its workout's category colour, split corner to corner when there were two."""
    first = week_start(today) - timedelta(weeks=HEATMAP_WEEKS - 1)
    by_day: dict[date, list[str]] = {}
    for w in _between(first, week_start(today) + timedelta(days=6)).order_by("started_at"):
        by_day.setdefault(timezone.localtime(w.started_at).date(), []).append(
            category_of(w, cats)["slot"]
        )
    weeks = []
    for c in range(HEATMAP_WEEKS):
        start = first + timedelta(weeks=c)
        days = []
        for r in range(7):
            d = start + timedelta(days=r)
            days.append(
                {
                    "date": d,
                    "slots": by_day.get(d, [])[:2],
                    "future": d > today,
                    "today": d == today,
                }
            )
        weeks.append(
            {"start": start, "days": days, "selected": start == selected, "url": week_url(start)}
        )
    return weeks


def gym_tracker(selected: date) -> dict:
    """Gym visits (days with a lifted workout) in the selected week against the goal,
    and the total over the selected week and the 3 before it."""
    first = selected - timedelta(weeks=GYM_WINDOW_WEEKS - 1)
    visit_days: set[date] = set()
    workouts = _between(first, selected + timedelta(days=6)).prefetch_related(
        "exercises__exercise", "exercises__sets"
    )
    for w in workouts:
        if is_gym_visit(w):
            visit_days.add(timezone.localtime(w.started_at).date())
    this_week = sum(1 for d in visit_days if d >= selected)
    total = len(visit_days)
    return {
        "goal": GYM_GOAL,
        "visits": this_week,
        "left": max(GYM_GOAL - this_week, 0),
        "lamps": [k < this_week for k in range(max(GYM_GOAL, this_week))],
        "total": total,
        "total_digits": seven_seg(total, 2),
    }


def _dashes(width: int) -> list[list[dict]]:
    from trackers.meals.views import SEVEN_SEG_SHAPES

    return [[{"points": pts, "on": name == "g"} for name, pts in SEVEN_SEG_SHAPES.items()]] * width


def days_since(today: date) -> list[dict]:
    """Days since the last push, pull and legs workout, counted from today."""
    last: dict[str, date] = {}
    names = Workout.objects.filter(started_at__lt=_bounds(today, today)[1])
    for name, at in names.order_by("-started_at").values_list("name", "started_at").iterator():
        key = category_key(name)
        if key in SPLITS and key not in last:
            last[key] = timezone.localtime(at).date()
            if len(last) == len(SPLITS):
                break
    out = []
    for key in SPLITS:
        days = (today - last[key]).days if key in last else None
        digits = seven_seg(min(days, 99), 2) if days is not None else _dashes(2)
        out.append({"key": key, "days": days, "digits": digits})
    return out


# Workout cards -------------------------------------------------------------------


def week_workouts(start: date, weight: float | None, cats: dict) -> list[Workout]:
    """The week's workouts, newest first, dressed for the cassette-label cards."""
    workouts = list(
        _between(start, start + timedelta(days=6))
        .prefetch_related("exercises__exercise", "exercises__sets")
        .order_by("-started_at")
    )
    session_records: dict[int, dict[int, list[str]]] = {}
    for w in workouts:
        annotate_workout(w, weight)
        w.cat = category_of(w, cats)
        w.local = timezone.localtime(w.started_at)
        w.clock_digits = seven_seg(int(w.local.strftime("%H%M")), 4)
        blocks = list(w.exercises.all())
        cardio_only = bool(blocks) and all(is_cardio_block(we) for we in blocks)
        km = sum(s.distance_m or 0 for we in blocks for s in we.sets.all()) / 1000
        minutes = round(w.duration_seconds / 60) if w.duration_seconds else None
        w.stats = [
            {"key": "min", "label": "min", "value": minutes},
            {"key": "kcal", "label": "kcal", "value": round(w.kcal) if w.kcal else None},
            {"key": "sets", "label": "km", "value": round(km, 1)} if cardio_only
            else {"key": "sets", "label": "sets", "value": sum(we.set_count() for we in blocks)},
        ]  # fmt: skip
        for we in blocks:
            if we.exercise_id not in session_records:
                session_records[we.exercise_id] = {
                    s.workout.pk: s.records for s in records.history(we.exercise)
                }
            we.prs = session_records[we.exercise_id].get(w.pk, [])
            we.cardio = is_cardio_block(we)
            we.best = we.best_set()
            we.n = we.set_count()
            we.warmups = sum(1 for s in we.sets.all() if s.kind == Set.Kind.WARMUP)
            we.segs = range(min(we.n, MAX_PIPS))
            we.warm_segs = range(min(we.warmups, MAX_WARMUP_PIPS))
    return workouts


# Side third ----------------------------------------------------------------------


def recent_records(days: int = RECORD_DAYS, limit: int = 6) -> list[dict]:
    """Sessions in the last `days` that set a record, newest first, one row each."""
    since = timezone.now() - timedelta(days=days)
    found = []
    for exercise in ExerciseType.objects.filter(uses__workout__started_at__gte=since).distinct():
        for session in records.history(exercise):
            if session.workout.started_at >= since and session.records:
                found.append(
                    {
                        "exercise": exercise,
                        "label": session.records[0],
                        "workout": session.workout,
                        "value": session.best.summary() if session.best else "",
                    }
                )
    found.sort(key=lambda r: r["workout"].started_at, reverse=True)
    return found[:limit]


def recent_exercises(limit: int = 8):
    return (
        ExerciseType.objects.annotate(
            sessions=Count("uses__workout", distinct=True), last=Max("uses__workout__started_at")
        )
        .filter(sessions__gt=0)
        .order_by("-last")[:limit]
    )
