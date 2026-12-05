"""Rough calorie estimates for activities: kcal = MET x body weight (kg) x hours.

MET values follow the Compendium of Physical Activities. Walks, runs and rides use
their speed when both distance and time are known. A guide, not a measurement.
"""

from __future__ import annotations

from trackers.exercise.calories import CYCLE, RUN, WALK, _interpolate

# First keyword found in the kind wins. (keywords, MET, speed table or None)
KINDS = [
    (("run", "jog"), 9.8, RUN),
    (("hike", "hiking", "trek", "hillwalk", "scramble"), 6.0, None),
    (("walk", "stroll", "ramble"), 3.5, WALK),
    (("cycl", "bike", "ride", "biking", "mtb"), 7.5, CYCLE),
    (("climb", "boulder"), 7.5, None),
    (("swim",), 6.0, None),
    (("football", "soccer", "rugby", "hockey", "basketball", "netball"), 7.0, None),
    (("tennis", "squash", "badminton", "padel"), 7.0, None),
    (("kayak", "canoe", "paddle", "rowing"), 5.0, None),
    (("ski", "snowboard"), 6.0, None),
    (("skat",), 7.0, None),
    (("danc",), 5.0, None),
    (("yoga", "stretch", "pilates"), 2.5, None),
    (("golf",), 4.8, None),
    (("garden", "dig"), 3.8, None),
    (("out and about", "town", "shopping", "errand", "wander"), 3.0, None),
]
DEFAULT_MET = 4.0
EFFORT_SCALE = {"easy": 0.8, "moderate": 1.0, "hard": 1.25}


def _entry(kind: str):
    for keywords, met, table in KINDS:
        if any(k in kind for k in keywords):
            return met, table
    return None


def is_ride(kind: str) -> bool:
    found = _entry(kind)
    return found is not None and found[1] is CYCLE


def met(activity) -> float:
    found = _entry(activity.kind)
    value, table = found if found else (DEFAULT_MET, None)
    if table and activity.duration_s and activity.distance_m:
        speed = activity.distance_m / 1000 / (activity.duration_s / 3600)
        value = _interpolate(table, speed)
    elif activity.effort:
        # A speed already says how hard it was; the effort word only helps without one.
        value *= EFFORT_SCALE.get(activity.effort, 1.0)
    return value


def kcal(activity, weight_kg: float | None) -> float | None:
    if not weight_kg or not activity.duration_s:
        return None
    return met(activity) * weight_kg * activity.duration_s / 3600


def annotate(activities, weight_kg: float | None):
    for a in activities:
        a.kcal = kcal(a, weight_kg)
    return activities
