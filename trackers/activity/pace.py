"""Your pace for walks, hikes, runs and rides, learned from what you log (Ben, 5 Dec).

When an activity of one of these kinds comes with only a distance or only a time, the
other is worked out from your usual pace and marked as an estimate. The usual pace is
the median of your last LEARN_FROM activities of that kind with both a measured time and
a measured distance; until there are MIN_LEARNED of them, a typical pace stands in.
"""

from __future__ import annotations

from dataclasses import dataclass
from statistics import median

from trackers.activity.models import Activity
from trackers.activity.page import LABELS, family

PACED = ("walk", "hike", "run", "ride")
TYPICAL_S_PER_KM = {"walk": 720, "hike": 900, "run": 360, "ride": 180}  # 5, 4, 10, 20 km/h
LEARN_FROM = 10
MIN_LEARNED = 3
MIN_KM = 0.5  # shorter ones are too noisy to learn from


@dataclass
class Pace:
    fam: str
    s_per_km: float
    learned_from: int  # 0 means the typical pace

    def text(self) -> str:
        if self.fam == "ride":
            return f"{3600 / self.s_per_km:.1f} km/h"
        minutes, seconds = divmod(round(self.s_per_km), 60)
        return f"{minutes}:{seconds:02d} /km"

    def source(self) -> str:
        what = LABELS[self.fam]
        if self.learned_from:
            return f"your usual pace for {what}, {self.text()} over your last {self.learned_from}"
        return f"a typical pace for {what}, {self.text()}, until you've logged a few more"


def is_paced(kind: str) -> bool:
    return family(kind) in PACED


def usual_pace(kind: str, exclude_pk: int | None = None) -> Pace | None:
    fam = family(kind)
    if fam not in PACED:
        return None
    measured = (
        Activity.objects.filter(
            duration_s__isnull=False,
            distance_m__gte=MIN_KM * 1000,
            duration_estimated=False,
            distance_estimated=False,
        )
        .exclude(pk=exclude_pk)
        .order_by("-started_at")
    )
    paces = []
    for a in measured.iterator():
        if family(a.kind) == fam:
            paces.append(a.duration_s / (a.distance_m / 1000))
            if len(paces) == LEARN_FROM:
                break
    if len(paces) >= MIN_LEARNED:
        return Pace(fam, median(paces), len(paces))
    return Pace(fam, TYPICAL_S_PER_KM[fam], 0)


def fill_in(activity: Activity) -> str:
    """Work out a missing time or distance on a paced activity that has the other.
    Returns a note on what was estimated, or "" when nothing was."""
    has_time = bool(activity.duration_s) and not activity.duration_estimated
    has_km = bool(activity.distance_m) and not activity.distance_estimated
    if has_time == has_km:
        return ""
    pace = usual_pace(activity.kind, exclude_pk=activity.pk)
    if pace is None:
        return ""
    if has_time:
        activity.distance_m = round(activity.duration_s / pace.s_per_km * 1000, -1)
        activity.distance_estimated = True
        return f"distance estimated from {pace.source()}"
    activity.duration_s = round(activity.distance_m / 1000 * pace.s_per_km / 60) * 60
    activity.duration_estimated = True
    return f"time estimated from {pace.source()}"


def compare(activity: Activity) -> dict | None:
    """This activity's pace against the usual one, for the detail page. None for
    unpaced kinds, or when the activity has no pace of its own."""
    usual = usual_pace(activity.kind, exclude_pk=activity.pk)
    if usual is None:
        return None
    out = {"usual": usual, "delta": "", "faster": None}
    if activity.duration_s and activity.distance_m and not activity.estimated:
        mine = activity.duration_s / (activity.distance_m / 1000)
        if usual.fam == "ride":
            diff = 3600 / mine - 3600 / usual.s_per_km
            out["faster"] = diff > 0
            out["delta"] = f"{abs(diff):.1f} km/h"
        else:
            diff = round(usual.s_per_km - mine)
            out["faster"] = diff > 0
            minutes, seconds = divmod(abs(diff), 60)
            out["delta"] = f"{minutes}:{seconds:02d} /km" if minutes else f"{seconds}s /km"
        if out["delta"] in ("0.0 km/h", "0s /km"):
            out["faster"] = None
    return out


def summary() -> list[str]:
    """One line per paced family that has a learned pace, for brigit's context."""
    out = []
    for fam in PACED:
        pace = usual_pace(fam)
        if pace and pace.learned_from:
            out.append(f"{LABELS[fam]} {pace.text()}")
    return out
