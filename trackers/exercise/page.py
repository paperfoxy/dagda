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

import re
from collections import Counter

WEEK_SIDE = 3  # weeks shown either side of the selected one on the drum
HEATMAP_WEEKS = 12
# Weekly goals for option C's gauges. These would move to Settings.
GOALS = {"sessions": 4, "minutes": 150, "sets": 60, "km": 15}


GYM_GOAL = 4  # gym visits a week (Ben's goal); would move to Settings
STREAK_WEEKS = 4
# Workout categories come from the workout's name. Push, pull and legs always have
# a colour; any other name used more than 3 times gets the next spare colour, and
# the rest show as a general workout.
FIXED_CATEGORIES = {"push": "push", "pull": "pull", "leg": "legs", "legs": "legs"}
SPARE_SLOTS = 3
CATEGORY_MIN_USES = 4  # "more than 3 times"
_FILLER = re.compile(r"\b(day|workout|session|morning|evening|afternoon|lunchtime|lunch|early|late|night|quick|the|a)\b")


def category_key(name: str) -> str:
    words = _FILLER.sub(" ", (name or "").lower())
    words = " ".join(re.sub(r"[^a-z ]", " ", words).split())
    for word in words.split():
        if word in FIXED_CATEGORIES:
            return FIXED_CATEGORIES[word]
    return words


def categories() -> dict[str, dict]:
    """Every category key with its colour slot and label. Unlisted keys are general."""
    counts = Counter(category_key(n) for n in Workout.objects.values_list("name", flat=True))
    out = {k: {"key": k, "slot": k, "label": k} for k in ("push", "pull", "legs")}
    spare = 1
    for key, n in counts.most_common():
        if key in out or not key or n < CATEGORY_MIN_USES or spare > SPARE_SLOTS:
            continue
        out[key] = {"key": key, "slot": f"x{spare}", "label": key}
        spare += 1
    for k, c in out.items():
        c["uses"] = counts.get(k, 0)
    return out


def category_of(workout: Workout, cats: dict) -> dict:
    return cats.get(category_key(workout.name), {"key": "general", "slot": "general", "label": "general"})


def is_gym_visit(workout: Workout) -> bool:
    """A gym visit is any workout with a lifted (weighted or rep-counted) exercise.
    A run on its own isn't one."""
    return any(not _is_cardio_block(we) for we in workout.exercises.all())


def gym_tracker(selected: date) -> dict:
    """The selected week's visits against the goal, and the 4 weeks ending with it."""
    first = selected - timedelta(weeks=STREAK_WEEKS - 1)
    lo, hi = _bounds(first, selected + timedelta(days=6))
    days_by_week: dict[date, set] = {}
    for w in Workout.objects.filter(started_at__gte=lo, started_at__lt=hi).prefetch_related("exercises__exercise", "exercises__sets"):
        if is_gym_visit(w):
            d = timezone.localtime(w.started_at).date()
            days_by_week.setdefault(week_start(d), set()).add(d)
    weeks = []
    for i in range(STREAK_WEEKS):
        s = first + timedelta(weeks=i)
        n = len(days_by_week.get(s, ()))
        weeks.append({"start": s, "visits": n, "hit": n >= GYM_GOAL,
                      "lamps": [k < n for k in range(max(GYM_GOAL, n))], "selected": s == selected})
    this = weeks[-1]["visits"]
    total = sum(w["visits"] for w in weeks)
    return {"goal": GYM_GOAL, "visits": this, "left": max(GYM_GOAL - this, 0),
            "lamps": weeks[-1]["lamps"], "weeks": weeks, "total": total,
            "target": GYM_GOAL * STREAK_WEEKS, "hit_weeks": sum(w["hit"] for w in weeks),
            "visit_digits": seven_seg(this, 1), "total_digits": seven_seg(total, 2),
            "segments": [{"lit": k < total} for k in range(GYM_GOAL * STREAK_WEEKS)]}


def days_since(today: date, cats: dict) -> list[dict]:
    """Days since the last push, pull and legs workout (0 = today)."""
    last: dict[str, date] = {}
    for name, at in Workout.objects.order_by("-started_at").values_list("name", "started_at")[:400]:
        key = category_key(name)
        if key in ("push", "pull", "legs") and key not in last:
            last[key] = timezone.localtime(at).date()
    out = []
    for key in ("push", "pull", "legs"):
        n = (today - last[key]).days if key in last else None
        out.append({"key": key, "days": n, "digits": seven_seg(min(n, 99), 2) if n is not None else [[{"points": p, "on": n2 == "g"} for n2, p in __import__("trackers.meals.views", fromlist=["x"]).SEVEN_SEG_SHAPES.items()]] * 2})
    return out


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
    pr_cache: dict[int, dict] = {}
    for w in workouts:
        annotate_workout(w, weight)
        w.kind = workout_kind(w)
        w.minutes = minutes(w)
        w.km = km(w)
        w.sets_n = working_sets(w)
        w.local = timezone.localtime(w.started_at)
        w.pr_count = 0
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
            if we.exercise_id not in pr_cache:
                pr_cache[we.exercise_id] = {x.workout.pk: x.records for x in records.history(we.exercise)}
            we.prs = pr_cache[we.exercise_id].get(w.pk, [])
            we.warmups = sum(1 for s in we.sets.all() if s.kind == Set.Kind.WARMUP)
            we.warm_segs = range(min(we.warmups, 3))
            we.best = we.best_set()
            we.n = we.set_count()
            we.segs = range(min(we.n, 8))
            w.pr_count += 1 if we.prs else 0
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


def heatmap(today: date, selected: date, cats: dict) -> list[dict]:
    """The last 12 weeks, one column per week, Monday at the top, each day coloured
    by its workout's category (split when there were two)."""
    first = week_start(today) - timedelta(weeks=HEATMAP_WEEKS - 1)
    lo, hi = _bounds(first, week_start(today) + timedelta(days=6))
    by_day: dict[date, list] = {}
    for w in Workout.objects.filter(started_at__gte=lo, started_at__lt=hi).order_by("started_at"):
        by_day.setdefault(timezone.localtime(w.started_at).date(), []).append(category_of(w, cats)["slot"])
    weeks = []
    for c in range(HEATMAP_WEEKS):
        col = []
        for r in range(7):
            d = first + timedelta(weeks=c, days=r)
            slots = by_day.get(d, [])[:2]
            col.append({"date": d, "slots": slots, "future": d > today, "today": d == today})
        start = first + timedelta(weeks=c)
        weeks.append({"start": start, "days": col, "selected": start == selected,
                      "month": start.strftime("%b") if c == 0 or start.day <= 7 else ""})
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
