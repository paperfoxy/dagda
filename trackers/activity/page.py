"""The Out and about page (Ben, 5 Dec): one week at a time on a drum, like the Gym page.

Top card: a 12-week heatmap coloured by kind on the left; on the right the week's
minutes per day stacked by kind, and three mini LCDs (minutes, against last week,
streak). Then a cassette label per activity. Side third: steps this week, personal
bests and the last 30 days by kind.
"""

from __future__ import annotations

from datetime import date, timedelta

from django.urls import reverse
from django.utils import timezone

from dagda import days
from dagda.days import bounds as day_bounds
from dagda.days import day_of, heatmap_first, week_start
from dagda.segments import clock
from journal.models import activity_goals
from trackers.activity.calories import annotate
from trackers.activity.models import Activity

WEEK_SIDE = 3  # weeks either side of the selected one on the drum
HEATMAP_WEEKS = 12
BEST_DAYS = 30

# Kinds are grouped into a few families, each with its own colour (.fam-<key>).
FAMILIES = [
    ("walk", ("walk", "stroll", "ramble", "out and about", "town", "wander", "errand")),
    ("hike", ("hike", "hiking", "trek", "hillwalk", "scramble")),
    ("run", ("run", "jog")),
    ("ride", ("cycl", "bike", "ride", "biking", "mtb")),
    (
        "sport",
        (
            "football",
            "soccer",
            "rugby",
            "tennis",
            "squash",
            "badminton",
            "padel",
            "hockey",
            "basketball",
            "netball",
            "golf",
        ),
    ),
    ("climb", ("climb", "boulder")),
]
LABELS = {
    "walk": "walks",
    "hike": "hikes",
    "run": "runs",
    "ride": "rides",
    "sport": "sport",
    "climb": "climbs",
    "other": "other",
}
ICONS = {
    "walk": "person-simple-walk",
    "hike": "mountains",
    "run": "person-simple-run",
    "ride": "person-simple-bike",
    "sport": "soccer-ball",
    "climb": "mountains",
    "other": "sneaker-move",
}
PACED = ("walk", "hike", "run", "ride")  # families where a fastest pace means something


def family(kind: str) -> str:
    for key, words in FAMILIES:
        if any(w in kind for w in words):
            return key
    return "other"


def families() -> list[tuple[str, str]]:
    return list(LABELS.items())


def week_url(start: date) -> str:
    return reverse("activity:activity_list") + f"?week={start.isoformat()}"


def _between(first: date, last: date):
    lo, hi = day_bounds(first)[0], day_bounds(last)[1]
    return Activity.objects.filter(started_at__gte=lo, started_at__lt=hi)


def week_strip(selected: date, today: date) -> list[dict]:
    first = selected - timedelta(weeks=WEEK_SIDE)
    filled = {
        week_start(day_of(at))
        for at in _between(first, selected + timedelta(weeks=WEEK_SIDE, days=6)).values_list(
            "started_at", flat=True
        )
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
                "today": start == week_start(today),
                "filled": start in filled,
                "url": week_url(start),
            }
        )
    return out


def heatmap(today: date, selected: date, keep: date | None = None) -> list[dict]:
    """12 weeks ending on this one (scrolled to keep the selected week in view), a column
    per week, Monday at the top, each day in the colour of its first activity's kind,
    split on the diagonal when it had two different kinds."""
    first = heatmap_first(today, selected, HEATMAP_WEEKS, keep)
    by_day: dict[date, list[str]] = {}
    for a in _between(first, first + timedelta(weeks=HEATMAP_WEEKS, days=-1)).order_by(
        "started_at"
    ):
        by_day.setdefault(day_of(a.started_at), []).append(family(a.kind))
    weeks = []
    for c in range(HEATMAP_WEEKS):
        start = first + timedelta(weeks=c)
        days = []
        for r in range(7):
            d = start + timedelta(days=r)
            fams = list(dict.fromkeys(by_day.get(d, [])))[:2]
            days.append(
                {
                    "fam": fams[0] if fams else "",
                    "fam2": fams[1] if len(fams) > 1 else "",
                    "future": d > today,
                    "today": d == today,
                }
            )
        weeks.append(
            {"start": start, "days": days, "selected": start == selected, "url": week_url(start)}
        )
    return weeks


def week_chart(selected: date, today: date) -> list[dict]:
    """Minutes per day of the selected week, stacked by family."""
    acts = list(_between(selected, selected + timedelta(days=6)))
    days = []
    for i in range(7):
        d = selected + timedelta(days=i)
        mins: dict[str, int] = {}
        for a in acts:
            if day_of(a.started_at) == d:
                f = family(a.kind)
                mins[f] = mins.get(f, 0) + (a.minutes or 0)
        days.append(
            {
                "day": d,
                "mins": mins,
                "total": sum(mins.values()),
                "today": d == today,
                "future": d > today,
            }
        )
    peak = max([d["total"] for d in days] + [60])
    for d in days:
        d["parts"] = [{"fam": f, "pc": round(m / peak * 100)} for f, m in d["mins"].items()]
    return days


def streak(upto: date) -> int:
    """Days in a row with an activity, ending on `upto` (or the day before, so a day
    that hasn't had one yet doesn't break it)."""
    done = {
        day_of(at)
        for at in Activity.objects.filter(started_at__lt=day_bounds(upto)[1]).values_list(
            "started_at", flat=True
        )
    }
    d = upto if upto in done else upto - timedelta(days=1)
    count = 0
    while d in done:
        count += 1
        d -= timedelta(days=1)
    return count


def week_stats(selected: date, today: date) -> list[dict]:
    """The mini LCDs under the week chart: minutes, against last week, streak."""
    mins = sum(a.minutes or 0 for a in _between(selected, selected + timedelta(days=6)))
    before = sum(
        a.minutes or 0
        for a in _between(selected - timedelta(weeks=1), selected - timedelta(days=1))
    )
    delta = mins - before
    days = streak(min(selected + timedelta(days=6), today))
    return [
        {"key": "minutes", "label": "minutes", "value": mins},
        {
            "key": "delta",
            "label": "vs last wk",
            "value": f"{delta:+d}",
            "cls": "up" if delta > 0 else "down" if delta < 0 else "",
        },
        {"key": "streak", "label": "streak", "value": f"{days}d"},
    ]


def dress(activities: list[Activity], weight: float | None) -> list[Activity]:
    """Attach what a card shows: kcal, family, icon, local time and clock digits."""
    annotate(activities, weight)
    for a in activities:
        a.fam = family(a.kind)
        a.icon = ICONS[a.fam]
        a.local = timezone.localtime(a.started_at)
        a.clock_digits = clock(a.local.strftime("%H%M"))
    return activities


def week_activities(selected: date, weight: float | None) -> list[Activity]:
    return dress(list(_between(selected, selected + timedelta(days=6))), weight)


def _short(n: int) -> str:
    """10000 -> "10k", 7500 -> "7.5k", 800 -> "800"."""
    return f"{n / 1000:g}k" if n >= 1000 else str(n)


def week_steps(selected: date, today: date) -> dict:
    """Steps per day of the selected week (the phone's count, else a typed total); days
    with neither show a dash. The goal is set in Settings (activity_goals)."""
    from trackers.steps.services import per_day

    step_goal = activity_goals()["steps"]
    counts = per_day(selected, selected + timedelta(days=6))
    days = [
        {
            "day": selected + timedelta(days=i),
            "n": counts.get(selected + timedelta(days=i)),
            "today": selected + timedelta(days=i) == today,
            "future": selected + timedelta(days=i) > today,
        }
        for i in range(7)
    ]
    peak = max([step_goal * 1.1] + [d["n"] or 0 for d in days])
    for d in days:
        d["pc"] = round((d["n"] or 0) / peak * 100)
        d["hit"] = (d["n"] or 0) >= step_goal
        d["k"] = f"{d['n'] / 1000:.1f}k" if d["n"] else ""
    known = [d["n"] for d in days if d["n"] is not None]
    return {
        "days": days,
        "goal_pc": round(step_goal / peak * 100),
        "goal_label": _short(step_goal),
        "avg": round(sum(known) / len(known)) if known else None,
    }


def bests() -> list[dict]:
    """Per family: the farthest and longest activity, and the fastest pace over 1 km."""
    acts = list(Activity.objects.all())
    out = []
    for key, label in LABELS.items():
        mine = [a for a in acts if family(a.kind) == key]
        if not mine:
            continue
        # Estimated times and distances never count as bests.
        far = max(mine, key=lambda a: 0 if a.distance_estimated else a.distance_m or 0)
        long = max(mine, key=lambda a: 0 if a.duration_estimated else a.duration_s or 0)
        row = {
            "fam": key,
            "label": label,
            "far": far if far.distance_m and not far.distance_estimated else None,
            "long": long if long.duration_s and not long.duration_estimated else None,
            "fast": None,
        }
        timed = [
            a
            for a in mine
            if a.distance_m and a.distance_m >= 1000 and a.duration_s and not a.estimated
        ]
        if timed and key in PACED:
            row["fast"] = min(timed, key=lambda a: a.duration_s / a.distance_m)
        out.append(row)
    return out


def month_by_kind(today: date) -> list[dict]:
    mins: dict[str, int] = {}
    for a in _between(today - timedelta(days=BEST_DAYS - 1), today):
        f = family(a.kind)
        mins[f] = mins.get(f, 0) + (a.minutes or 0)
    total = sum(mins.values()) or 1
    return [
        {"fam": f, "label": LABELS[f], "min": m, "pc": round(m / total * 100)}
        for f, m in sorted(mins.items(), key=lambda x: -x[1])
    ]


def parse_week(value: str, today: date) -> date:
    return week_start(days.parse_day(value) or today)
