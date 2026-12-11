"""Data for the exercise page: the week drum, the 12-week heatmap, the gym tracker,
days since each split, the week's workout cards and recent records.

Workout categories come from the workout's name ("Push day", "Pull", "Legs").
Push, pull and legs always have a colour; any other name used more than 3 times
takes the next spare colour; the rest show as "other".
"""

from __future__ import annotations

import re
from collections import Counter
from datetime import date, datetime, timedelta

from django.db.models import Count, Max
from django.urls import reverse
from django.utils import timezone

from dagda.days import bounds as day_bounds
from dagda.days import day_of, heatmap_first, week_start
from dagda.segments import clock, dashes, seven_seg
from journal.models import activity_goals
from trackers.exercise import records
from trackers.exercise.calories import annotate_workout, is_cardio
from trackers.exercise.models import ExerciseType, Set, Workout

WEEK_SIDE = 3  # weeks shown either side of the selected one on the drum
HEATMAP_WEEKS = 12
GYM_WINDOW_WEEKS = 4  # "last 4 weeks" counts the selected week and the 3 before it
SPLITS = ("push", "pull", "legs")
SPARE_SLOTS = 3  # colours for other often-used names: x1, x2, x3
CATEGORY_MIN_USES = 4  # "more than 3 times"
MAX_PIPS = 8  # set pips on a card line
MAX_WARMUP_PIPS = 3
RECORD_DAYS = 30
RECORD_MIN_SESSIONS = 4  # an exercise needs more than 3 sessions in the window to show records

_ALIASES = {"push": "push", "pull": "pull", "leg": "legs", "legs": "legs"}
_FILLER = re.compile(
    r"\b(day|workout|session|morning|evening|afternoon|lunchtime|lunch|early|late|night|quick|the|a)\b"
)
OTHER = {"key": "other", "slot": "other", "label": "other"}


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
    return cats.get(category_key(workout.name), OTHER)


# Dates -------------------------------------------------------------------------


HISTORY_PAGE = 12  # workout cards per page of history


def _bounds(first: date, last: date) -> tuple[datetime, datetime]:
    """Aware datetimes from the start of `first` to the end of `last` (Dagda days)."""
    return day_bounds(first)[0], day_bounds(last)[1]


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
    """A workout at the gym with any lifted exercise. A run on its own isn't a gym visit,
    and nor is a session at home (Ben, 8 Dec)."""
    return not workout.at_home and any(not is_cardio_block(we) for we in workout.exercises.all())


# Top card ------------------------------------------------------------------------


def week_strip(selected: date, today: date) -> list[dict]:
    this_week = week_start(today)
    first = selected - timedelta(weeks=WEEK_SIDE)
    last = selected + timedelta(weeks=WEEK_SIDE, days=6)
    filled = {
        week_start(day_of(at)) for at in _between(first, last).values_list("started_at", flat=True)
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


def heatmap(today: date, selected: date, cats: dict, keep: date | None = None) -> list[dict]:
    """12 weeks ending on this one (scrolled to keep the selected week in view), a column
    per week, Monday at the top. Each day takes its workout's category colour, split
    corner to corner when there were two."""
    first = heatmap_first(today, selected, HEATMAP_WEEKS, keep)
    by_day: dict[date, list[str]] = {}
    away: set[date] = set()  # days with a session at the gym
    for w in _between(first, first + timedelta(weeks=HEATMAP_WEEKS, days=-1)).order_by(
        "started_at"
    ):
        by_day.setdefault(day_of(w.started_at), []).append(category_of(w, cats)["slot"])
        if not w.at_home:
            away.add(day_of(w.started_at))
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
                    # only sessions at home that day (Ben, 8 Dec)
                    "home": d in by_day and d not in away,
                    "future": d > today,
                    "today": d == today,
                }
            )
        weeks.append(
            {"start": start, "days": days, "selected": start == selected, "url": week_url(start)}
        )
    return weeks


def gym_tracker(selected: date) -> dict:
    """Gym visits (days with a lifted workout at the gym, not at home) in the selected week
    against the goal, and the total over the selected week and the 3 before it. The goal
    (visits a week) is set in Settings (activity_goals)."""
    goal = activity_goals(day=selected)["gym"]
    first = selected - timedelta(weeks=GYM_WINDOW_WEEKS - 1)
    visit_days: set[date] = set()
    workouts = _between(first, selected + timedelta(days=6)).prefetch_related(
        "exercises__exercise", "exercises__sets"
    )
    for w in workouts:
        if is_gym_visit(w):
            visit_days.add(day_of(w.started_at))
    this_week = sum(1 for d in visit_days if d >= selected)
    total = len(visit_days)
    return {
        "goal": goal,
        "visits": this_week,
        "left": max(goal - this_week, 0),
        # One lamp per goal visit. Past the goal the lamps catch fire in order, one
        # per extra visit: 5 visits = first lamp on fire, the other three lit.
        "lamps": [
            "fire" if k < this_week - goal else "lit" if k < this_week else "" for k in range(goal)
        ],
        "on_fire": this_week > goal,
        "total": total,
        "total_digits": seven_seg(total, 2),
    }


def days_since(today: date) -> list[dict]:
    """Days since the last push, pull and legs workout, counted from today."""
    last: dict[str, date] = {}
    names = Workout.objects.filter(started_at__lt=_bounds(today, today)[1])
    for name, at in names.order_by("-started_at").values_list("name", "started_at").iterator():
        key = category_key(name)
        if key in SPLITS and key not in last:
            last[key] = day_of(at)
            if len(last) == len(SPLITS):
                break
    out = []
    for key in SPLITS:
        days = (today - last[key]).days if key in last else None
        digits = seven_seg(min(days, 99), 2) if days is not None else dashes(2)
        out.append({"key": key, "days": days, "digits": digits})
    return out


# Workout cards -------------------------------------------------------------------


def week_workouts(start: date, weight: float | None, cats: dict) -> list[Workout]:
    """The week's workouts, newest first, dressed for the cassette-label cards."""
    return _dress(_between(start, start + timedelta(days=6)), weight, cats)


def history_page(
    start: date, weight: float | None, cats: dict, before: datetime | None = None
) -> tuple[list[Workout], datetime | None]:
    """The selected week's workouts and every earlier one, newest first, a page at a
    time. The first page holds the whole selected week (at least HISTORY_PAGE cards);
    `before` continues from the last card shown. Each card that starts an earlier
    week carries `week_head`, the Monday of that week. Returns the cards and the cursor
    for the next page (None at the end of history)."""
    _, end = _bounds(start, start + timedelta(days=6))
    qs = Workout.objects.filter(started_at__lt=before or end)
    size = HISTORY_PAGE
    if before is None:
        size = max(size, _between(start, start + timedelta(days=6)).count())
    rows = list(qs.order_by("-started_at")[: size + 1])
    more = len(rows) > size
    rows = rows[:size]
    workouts = _dress(Workout.objects.filter(pk__in=[w.pk for w in rows]), weight, cats)
    prev = week_start(day_of(before)) if before else start
    for w in workouts:
        wk = week_start(day_of(w.started_at))
        w.week_head = wk if wk != prev else None
        prev = wk
    return workouts, (workouts[-1].started_at if more and workouts else None)


def _dress(qs, weight: float | None, cats: dict) -> list[Workout]:
    workouts = list(
        qs.prefetch_related("exercises__exercise", "exercises__sets", "watch_sessions").order_by(
            "-started_at"
        )
    )
    session_records: dict[int, dict[int, list[str]]] = {}
    for w in workouts:
        annotate_workout(w, weight)
        w.cat = category_of(w, cats)
        w.local = timezone.localtime(w.started_at)
        w.day = day_of(w.started_at)  # the Dagda day: 01:00 counts to the evening before
        w.clock_digits = clock(w.local.strftime("%H%M"))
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


def recent_records(days: int = RECORD_DAYS, limit: int = 12) -> list[dict]:
    """Sessions in the last `days` that set a record, newest first, one row each.
    Only exercises done more than 3 times in that window count, so a one-off
    exercise doesn't fill the ticker with first-time "records"."""
    since = timezone.now() - timedelta(days=days)
    found = []
    regulars = (
        ExerciseType.objects.filter(uses__workout__started_at__gte=since)
        .annotate(recent=Count("uses__workout", distinct=True))
        .filter(recent__gte=RECORD_MIN_SESSIONS)
    )
    for exercise in regulars:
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


# Muscle groups ---------------------------------------------------------------------
# The first match in the exercise name wins, so more specific names come first.
# Each group belongs to a split, which gives it its colour.
MUSCLES = [
    ("hamstrings", "legs",
     ("romanian", "rdl", "leg curl", "hamstring", "good morning", "stiff leg")),
    ("calves", "legs", ("calf",)),
    ("glutes", "legs", ("hip thrust", "glute", "kickback")),
    ("quads", "legs", ("squat", "leg press", "lunge", "leg extension", "step up", "hack")),
    ("triceps", "push", ("tricep", "pushdown", "skull", "dip", "close grip")),
    ("shoulders", "push",
     ("overhead press", "shoulder", "lateral raise", "front raise", "military", "arnold",
      "face pull", "rear delt")),
    ("chest", "push", ("bench", "chest", "fly", "flye", "push up", "push-up", "pec")),
    ("biceps", "pull", ("curl",)),
    ("back", "pull",
     ("deadlift", "row", "pulldown", "pull up", "pull-up", "chin", "lat ", "shrug")),
    ("core", "other",
     ("plank", "crunch", "sit up", "sit-up", "ab ", "abs", "leg raise", "russian twist")),
]  # fmt: skip
# Shown in split order: push, pull, legs, then core.
MUSCLE_ORDER = ["chest", "shoulders", "triceps", "back", "biceps",
                "quads", "hamstrings", "glutes", "calves", "core"]  # fmt: skip
# Lift progress shows these first when you do them, then your most-used weighted lifts.
MAIN_LIFTS = ("squat", "bench press", "deadlift", "overhead press")
WEEK_SET_TARGET = 10  # working sets a week per muscle group, a common minimum
VOLUME_SEGMENTS = 10
PROGRESS_LIFTS = 4
PROGRESS_WEEKS = 12


def muscle_of(exercise: ExerciseType) -> tuple[str, str] | None:
    name = f"{exercise.key} "
    for muscle, split, words in MUSCLES:
        if any(w in name for w in words):
            return muscle, split
    return None


def week_volume(workouts: list[Workout]) -> list[dict]:
    """Working sets per muscle group in the week (each exercise counts for its main
    muscle only), against WEEK_SET_TARGET. Uses the dressed week_workouts list."""
    sets: Counter = Counter()
    for w in workouts:
        for we in w.exercises.all():
            found = muscle_of(we.exercise) if not we.cardio else None
            if found:
                sets[found[0]] += we.n
    top = max([WEEK_SET_TARGET * 1.5, *sets.values()])
    split_of = {m: split for m, split, _ in MUSCLES}
    rows = []
    for muscle in MUSCLE_ORDER:
        split = split_of[muscle]
        n = sets.get(muscle, 0)
        filled = n / top * VOLUME_SEGMENTS
        rows.append(
            {
                "muscle": muscle,
                "slot": split,
                "sets": n,
                "hit": n >= WEEK_SET_TARGET,
                "segs": [min(1.0, max(0.0, filled - i)) * 100 for i in range(VOLUME_SEGMENTS)],
                "target_pos": round(WEEK_SET_TARGET / top * 100, 1),
            }
        )
    return rows


# The stats the Lift progress keys switch between: key, key label, unit, what it plots.
PROGRESS_STATS = [
    ("e1rm", "1RM", "kg", "Best estimated 1RM each week, from sets of up to 15 reps"),
    ("top", "Top", "kg", "Heaviest working set each week"),
    ("volume", "Vol", "kg", "Volume each week: weight × reps over every working set"),
    ("reps", "Reps", "reps", "Most reps in one working set each week"),
]


def _chart(weeks: dict[int, float]) -> dict:
    """One stat's weekly values as SVG polyline points in a 100 x 40 box."""
    lo_v, hi_v = min(weeks.values()), max(weeks.values())
    span = (hi_v - lo_v) or 1
    ordered = sorted(weeks.items())
    pts = [
        (round(w * 100 / (PROGRESS_WEEKS - 1), 1), round(36 - (v - lo_v) / span * 32, 1))
        for w, v in ordered
    ]
    now, change = ordered[-1][1], ordered[-1][1] - ordered[0][1]
    return {
        "points": " ".join(f"{x},{y}" for x, y in pts),
        "now": _num(now),
        "change": ("+" if change >= 0 else "−") + _num(abs(change)),
        "down": change < 0,
    }


def _num(v: float) -> str:
    """Whole numbers past 100 (volume, big lifts), one decimal below."""
    return f"{v:,.0f}" if v >= 100 or v == int(v) else f"{v:.1f}"


def lift_progress(today: date) -> list[dict]:
    """Each PROGRESS_STATS stat by week over the last 12 weeks for the most-used
    weighted lifts. The same lifts show whichever stat is picked."""
    first = week_start(today) - timedelta(weeks=PROGRESS_WEEKS - 1)
    lo, _ = _bounds(first, today)
    sets = (
        Set.objects.filter(
            workout_exercise__workout__started_at__gte=lo, weight_kg__gt=0, reps__gt=0
        )
        .exclude(kind=Set.Kind.WARMUP)
        .select_related("workout_exercise__exercise", "workout_exercise__workout")
    )
    stats: dict[int, dict[str, dict[int, float]]] = {}
    uses: Counter = Counter()
    names: dict[int, ExerciseType] = {}
    for s in sets:
        ex = s.workout_exercise.exercise
        week = (week_start(day_of(s.workout_exercise.workout.started_at)) - first).days // 7
        names[ex.pk] = ex
        uses[ex.pk] += 1
        mine = stats.setdefault(ex.pk, {key: {} for key, *_ in PROGRESS_STATS})
        e = records.e1rm(s.weight_kg, s.reps)
        if e:
            mine["e1rm"][week] = max(mine["e1rm"].get(week, 0), e)
        mine["top"][week] = max(mine["top"].get(week, 0), s.weight_kg)
        mine["volume"][week] = mine["volume"].get(week, 0) + s.weight_kg * s.reps
        mine["reps"][week] = max(mine["reps"].get(week, 0), s.reps)

    def rank(pk):
        key = names[pk].key
        main = next((i for i, lift in enumerate(MAIN_LIFTS) if key.startswith(lift)), None)
        return (main is None, main or 0, -uses[pk])

    out = []
    for pk in sorted((pk for pk in stats if len(stats[pk]["top"]) >= 2), key=rank)[:PROGRESS_LIFTS]:
        found = muscle_of(names[pk])
        charts = []
        for key, _, unit, _ in PROGRESS_STATS:
            weeks = stats[pk][key]
            chart = _chart(weeks) if len(weeks) >= 2 else None
            charts.append({"key": key, "unit": unit, "chart": chart})
        out.append(
            {
                "exercise": names[pk],
                "slot": found[1] if found else "other",
                "charts": charts,
            }
        )
    return out


# Workout detail --------------------------------------------------------------------


def workout_detail(workout_pk: int, weight: float | None, cats: dict) -> Workout:
    """One workout dressed like its card, plus per-set rows, a comparison with the
    previous session of each exercise, the muscles it worked and its records."""
    w = _dress(Workout.objects.filter(pk=workout_pk), weight, cats)[0]
    blocks = list(w.exercises.all())
    tonnage = sum(
        (s.weight_kg or 0) * (s.reps or 0)
        for we in blocks for s in we.sets.all() if s.kind != Set.Kind.WARMUP
    )  # fmt: skip
    dist = sum(s.distance_m or 0 for we in blocks for s in we.sets.all())
    secs = sum(s.duration_s or 0 for we in blocks for s in we.sets.all() if s.distance_m)
    if not tonnage and dist and secs:
        pace = records._clock(secs * 1000 / dist)
        w.stats.append({"key": "vol", "label": "per km", "value": 0, "text": pace})
    else:
        w.stats.append({"key": "vol", "label": "kg lifted", "value": round(tonnage) or None})
    _watch(w)
    muscles: Counter = Counter()
    w.records = []
    for we in blocks:
        sets = list(we.sets.all())
        top = max((s.weight_kg or 0 for s in sets), default=0)
        best_e = max((records.e1rm(s.weight_kg, s.reps) or 0 for s in sets), default=0)
        we.rows = []
        work_n = 0
        for s in sets:
            warm = s.kind == Set.Kind.WARMUP
            if not warm:
                work_n += 1
            e = records.e1rm(s.weight_kg, s.reps)
            we.rows.append(
                {
                    "set": s,
                    "label": "W" if warm else str(work_n),
                    "warm": warm,
                    "e1rm": e,
                    "top": bool(e) and not warm and e == best_e,
                    "bar": round((s.weight_kg or 0) / top * 100) if top else 0,
                    "km": round(s.distance_m / 1000, 2) if s.distance_m else None,
                    "time": records._clock(s.duration_s) if s.duration_s else None,
                }
            )
        history = records.history(we.exercise)
        mine = next((i for i, h in enumerate(history) if h.workout.pk == w.pk), None)
        prev = history[mine - 1] if mine else None
        we.prev = prev
        we.delta = None
        if prev and prev.e1rm and history[mine].e1rm:
            we.delta = round(history[mine].e1rm - prev.e1rm, 1)
        we.e1rm = history[mine].e1rm if mine is not None else None
        found = muscle_of(we.exercise) if not we.cardio else None
        if found:
            muscles[(found[0], found[1])] += we.n
        if we.prs:
            w.records.append({"exercise": we.exercise, "label": ", ".join(we.prs), "best": we.best})
    top = max(muscles.values(), default=1)
    w.muscles = [
        {"muscle": m, "slot": slot, "sets": n, "pct": round(n / top * 100)}
        for (m, slot), n in muscles.most_common()
    ]
    return w


# Exercises list and exercise page ---------------------------------------------------

EXERCISE_GROUPS = [
    ("push", "Push"),
    ("pull", "Pull"),
    ("legs", "Legs"),
    ("cardio", "Cardio"),
    ("other", "Other"),
]
SPARK_SESSIONS = 12  # sessions in an exercise's sparkline on the Exercises list


def _spark(values: list[float], height: float = 36, top: float = 4) -> str:
    """SVG polyline points for values in a 100 x 40 box (left to right, oldest first)."""
    if len(values) < 2:
        return ""
    lo, hi = min(values), max(values)
    span = (hi - lo) or 1
    step = 100 / (len(values) - 1)
    return " ".join(
        f"{round(i * step, 1)},{round(height - (v - lo) / span * (height - top), 1)}"
        for i, v in enumerate(values)
    )


def _session_value(exercise: ExerciseType, session: records.Session) -> float | None:
    """What the exercise's trend follows: e1RM for lifts, distance for cardio, reps otherwise."""
    if is_cardio(exercise):
        return sum(s.distance_m or 0 for s in session.sets) / 1000 or None
    return session.e1rm or max((s.reps or 0 for s in session.sets), default=0) or None


def _group(exercise: ExerciseType) -> tuple[str, str]:
    """(group key, colour slot) for an exercise."""
    if is_cardio(exercise):
        return "cardio", "x1"
    found = muscle_of(exercise)
    return (found[1], found[1]) if found else ("other", "other")


def exercise_cards() -> list[dict]:
    """Every exercise you've done, grouped push/pull/legs/cardio/other, most recent
    first within a group, each with its muscle, sparkline, best set and last date."""
    exercises = (
        ExerciseType.objects.annotate(
            sessions=Count("uses__workout", distinct=True), last=Max("uses__workout__started_at")
        )
        .filter(sessions__gt=0)
        .order_by("-last")
    )
    groups: dict[str, list] = {key: [] for key, _ in EXERCISE_GROUPS}
    for ex in exercises:
        hist = records.history(ex)
        values = [v for v in (_session_value(ex, s) for s in hist) if v]
        key, slot = _group(ex)
        found = muscle_of(ex)
        ex.slot = slot
        ex.muscle = "cardio" if key == "cardio" else (found[0] if found else "")
        ex.spark = _spark(values[-SPARK_SESSIONS:])
        ex.best = max(
            (s.best for s in hist if s.best),
            key=lambda s: (s.weight_kg or 0, s.distance_m or 0, s.reps or 0),
            default=None,
        )
        groups[key].append(ex)
    return [
        {"key": key, "label": label, "slot": groups[key][0].slot, "exercises": groups[key]}
        for key, label in EXERCISE_GROUPS
        if groups[key]
    ]


def exercise_page(exercise: ExerciseType) -> dict:
    """The exercise page: meters, a trend chart over every session, records and sessions."""
    hist = records.history(exercise)
    key, slot = _group(exercise)
    cardio = key == "cardio"
    points = [(s, _session_value(exercise, s)) for s in hist]
    points = [(s, v) for s, v in points if v]
    values = [v for _, v in points]
    chart = _spark(values, height=92, top=8) if len(values) > 1 else ""
    lo, hi = (min(values), max(values)) if values else (0, 0)
    marks = []
    if len(values) > 1:
        step = 100 / (len(values) - 1)
        for i, (s, v) in enumerate(points):
            if s.records:
                marks.append(
                    {"x": round(i * step, 1), "y": round(92 - (v - lo) / ((hi - lo) or 1) * 84, 1)}
                )
    heaviest = max((s.best.weight_kg or 0 for s in hist if s.best), default=0)
    meters = [
        {"key": "sessions", "label": "sessions", "value": len(hist)},
        {
            "key": "e1rm",
            "label": "km best" if cardio else "e1RM best",
            "value": round(hi, 1) if values else None,
        },
        {
            "key": "kg",
            "label": "km total" if cardio else "kg top",
            "value": round(sum(values), 1) if cardio else (heaviest or None),
        },
        {"key": "prs", "label": "PRs", "value": sum(len(s.records) for s in hist)},
    ]  # fmt: skip
    for s in hist:
        s.n = len(s.sets)
        s.local = timezone.localtime(s.workout.started_at)
        s.day = day_of(s.workout.started_at)
    return {
        "slot": slot,
        "cardio": cardio,
        "muscle": "cardio" if cardio else (muscle_of(exercise) or ("",))[0],
        "meters": meters,
        "chart": chart,
        "marks": marks,
        "low": lo,
        "high": hi,
        "first": hist[0].workout.started_at if hist else None,
        "unit": "km" if cardio else "kg e1RM",
        "records": records.personal_records(exercise, hist),
        "sessions": list(reversed(hist)),
    }


def _watch(w: Workout) -> None:
    """The watch's view of a workout (Health Connect sessions joined to it): each
    session with its clock times, and the span they cover."""
    sessions = sorted(w.watch_sessions.all(), key=lambda s: s.started_at)
    w.watch = None
    if not sessions:
        return
    start, end = sessions[0].started_at, max(s.ended_at for s in sessions)
    span = (end - start).total_seconds() or 1
    rows = []
    for s in sessions:
        rows.append(
            {
                "kind": s.kind,
                "start": timezone.localtime(s.started_at),
                "end": timezone.localtime(s.ended_at),
                "minutes": s.minutes,
                "left": round((s.started_at - start).total_seconds() / span * 100, 2),
                "width": round((s.ended_at - s.started_at).total_seconds() / span * 100, 2),
                "bike": "bike" in s.kind,
            }
        )
    w.watch = {
        "sessions": rows,
        "start": timezone.localtime(start),
        "end": timezone.localtime(end),
        "minutes": round(span / 60),
    }
