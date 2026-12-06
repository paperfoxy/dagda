"""Rough calorie estimates using METs: kcal = MET x body weight (kg) x hours.

MET values follow the Compendium of Physical Activities. Strength sets have no
recorded time, so each rep counts as a few seconds of work. Treat the results
as a guide, not a measurement.
"""

from __future__ import annotations

from trackers.exercise.models import ExerciseType, Set, Workout

SECONDS_PER_REP = 4
DEFAULT_SET_SECONDS = 30
REST_MET = 1.5  # standing about between sets
REST_BETWEEN_SETS_S = 90  # used when a workout has no recorded duration

# (km/h, MET) points, interpolated between.
RUN = [(6.4, 6.0), (8.0, 8.3), (9.7, 9.8), (11.3, 11.0), (12.9, 11.8), (14.5, 12.8), (16.1, 14.5)]
WALK = [(3.2, 2.8), (4.0, 3.0), (4.8, 3.5), (5.6, 4.3), (6.4, 5.0), (7.2, 7.0)]
CYCLE = [(14.0, 5.8), (17.7, 6.8), (20.9, 8.0), (24.1, 10.0), (28.0, 12.0)]

# First keyword found in the exercise name wins. (keywords, MET, speed table or None)
CARDIO = [
    (("run", "jog", "treadmill"), 9.8, RUN),
    (("walk", "hike"), 3.5, WALK),
    (("cycl", "bike", "ride", "spin"), 7.5, CYCLE),
    (("rowing", "rower", "row machine", "ergometer"), 7.0, None),  # not "seated row"
    (("ellipt", "cross trainer"), 5.0, None),
    (("swim",), 6.0, None),
    (("stair", "step mill", "stepmill"), 9.0, None),
    (("skip", "jump rope"), 11.0, None),
]
STRENGTH = [
    (("squat", "deadlift", "lunge", "clean", "snatch", "thruster", "leg press", "hip thrust"), 6.0),
    (("burpee", "kettlebell swing"), 8.0),
    (("push up", "push-up", "pull up", "pull-up", "chin up", "chin-up", "dip"), 3.8),
    (("plank", "crunch", "sit up", "sit-up", "ab "), 3.0),
]
STRENGTH_DEFAULT = 3.5


def _interpolate(table, speed):
    if speed <= table[0][0]:
        return table[0][1]
    for (s1, m1), (s2, m2) in zip(table, table[1:], strict=False):
        if speed <= s2:
            return m1 + (m2 - m1) * (speed - s1) / (s2 - s1)
    return table[-1][1]


def _cardio_entry(name: str):
    for keywords, met, table in CARDIO:
        if any(k in name for k in keywords):
            return met, table
    return None


def is_cardio(exercise: ExerciseType) -> bool:
    return _cardio_entry(exercise.key) is not None


def set_met(exercise: ExerciseType, s: Set) -> float:
    if exercise.met:
        return exercise.met
    name = exercise.key
    cardio = _cardio_entry(name)
    if cardio:
        met, table = cardio
        if table and s.distance_m and s.duration_s:
            return _interpolate(table, s.distance_m / 1000 / (s.duration_s / 3600))
        return met
    if s.distance_m or (s.duration_s and not s.reps):
        return 6.0  # timed or distance work we don't recognise
    for keywords, met in STRENGTH:
        if any(k in name for k in keywords):
            return met
    return STRENGTH_DEFAULT


def set_seconds(s: Set) -> int:
    if s.duration_s:
        return s.duration_s
    if s.reps:
        return s.reps * SECONDS_PER_REP
    return DEFAULT_SET_SECONDS


def set_kcal(exercise: ExerciseType, s: Set, weight_kg: float) -> float:
    return set_met(exercise, s) * weight_kg * set_seconds(s) / 3600


BIKE_WORDS = ("cycl", "bike", "spin")


def hr_kcal(avg_hr: float, minutes: float, weight_kg: float, age: int, sex: str) -> float:
    """Calories from average heart rate (Keytel et al. 2005, no VO2max), never below
    standing about. Meant for heart rates of roughly 90-150; a guide, like the rest."""
    if sex == "female":
        per_min = (-20.4022 + 0.4472 * avg_hr - 0.1263 * weight_kg + 0.074 * age) / 4.184
    else:
        per_min = (-55.0969 + 0.6309 * avg_hr + 0.1988 * weight_kg + 0.2017 * age) / 4.184
    floor = REST_MET * weight_kg / 60
    return max(per_min, floor) * minutes


def _scale(blocks, factor: float) -> None:
    for we in blocks:
        we.kcal *= factor
        we.kcal_hr = True
        for s in we.sets.all():
            if hasattr(s, "kcal"):  # only when the sets were prefetched
                s.kcal *= factor


def _heart_rate(workout: Workout, blocks: list, weight_kg: float, met_rest: float) -> None:
    """Swap the effort-level estimate for one from the watch's heart rate where it has
    one (Ben, 6 Dec). Bike sessions price the cycling exercises; the other sessions
    (weights) price everything else, rest included. Each part is spread over its
    exercises in proportion to their effort-level estimates."""
    sessions = [s for s in workout.watch_sessions.all() if s.avg_hr]
    if not sessions:
        return
    from journal.models import heart_profile

    heart = heart_profile(workout.user)
    if heart is None:
        return
    age, sex = heart
    bike_blocks = [we for we in blocks if any(k in we.exercise.key for k in BIKE_WORDS)]
    other_blocks = [we for we in blocks if we not in bike_blocks]
    bike = [s for s in sessions if any(k in s.kind for k in BIKE_WORDS)]
    other = [s for s in sessions if s not in bike]
    total = 0.0
    for part, sess, extra in ((bike_blocks, bike, 0.0), (other_blocks, other, met_rest)):
        met = sum(we.kcal for we in part) + extra
        if not sess:
            total += met
            continue
        hr = sum(hr_kcal(s.avg_hr, s.minutes, weight_kg, age, sex) for s in sess)
        if met > 0:
            _scale(part, hr / met)
        for we in part:
            we.watch_hr = round(
                sum(s.avg_hr * s.minutes for s in sess) / max(sum(s.minutes for s in sess), 1)
            )
        total += hr
    workout.kcal = total
    workout.kcal_hr = True


def annotate_workout(workout: Workout, weight_kg: float | None) -> None:
    """Attach kcal estimates to the workout, its exercises and sets (for templates).

    The workout total adds rest between sets at a low MET: the time left over from
    the recorded duration, or 90 seconds per strength set when there is none.
    """
    workout.kcal = None
    workout.kcal_hr = False
    if not weight_kg:
        return
    active_s = 0
    total = 0.0
    strength_sets = 0
    blocks = list(workout.exercises.all())
    for we in blocks:
        we.kcal = 0.0
        we.kcal_hr = False
        we.watch_hr = None
        cardio = is_cardio(we.exercise)
        for s in we.sets.all():
            s.kcal = set_kcal(we.exercise, s, weight_kg)
            we.kcal += s.kcal
            active_s += set_seconds(s)
            if not cardio and not s.duration_s:
                strength_sets += 1
        total += we.kcal
    if workout.duration_seconds:
        rest_s = max(workout.duration_seconds - active_s, 0)
    else:
        rest_s = max(strength_sets - 1, 0) * REST_BETWEEN_SETS_S
    met_rest = REST_MET * weight_kg * rest_s / 3600
    workout.kcal = total + met_rest
    _heart_rate(workout, blocks, weight_kg, met_rest)
