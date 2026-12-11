"""A made-up year of Dagda, for looking at the pages full (manage.py seed_demo).

Everything here is invented: a person who logs three meals and a snack or two most days,
lifts push / pull / legs about three times a week (mostly imported from Strong, some
typed), walks a lot, rides and hikes now and then, and sometimes trips brigit up. The
history has the odd failed, partial, undone and cancelled entry, and the newest entries
have questions still waiting, so every state shows somewhere.

Only ever run against an empty database (the command refuses otherwise). Seeded with a
fixed random seed, so two runs on the same day give the same data.
"""

from __future__ import annotations

import json
import random
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import transaction
from django.utils import timezone

from alerts.models import AlertPrefs
from devices.models import Device
from journal.models import (
    Alert,
    Clarification,
    Entry,
    Job,
    LLMCallLog,
    Profile,
    ToolCallLog,
)
from trackers.activity.models import Activity
from trackers.calendar.models import Calendar, Event
from trackers.exercise.models import ExerciseType, Set, Source, Workout, WorkoutExercise
from trackers.exercise.models import normalise_name as exercise_key
from trackers.meals.models import (
    Dish,
    Food,
    Meal,
    MealItem,
    RecipeItem,
    RecipeRating,
    normalise_name,
)
from trackers.sleep.models import Night
from trackers.steps.models import StepDay
from trackers.stock.models import StockItem
from trackers.water.models import Container, Drink
from trackers.weight.models import WeighIn

DEMO_USERNAME = "demo"
DEMO_PASSWORD = "dagda-demo"

# Tables that must be empty before seeding: anything a real Dagda would have in them.
GUARDED = (
    Entry,
    Meal,
    Food,
    Workout,
    ExerciseType,
    Activity,
    WeighIn,
    Drink,
    Night,
    StepDay,
    Alert,
    Device,
    Event,
    StockItem,
)


@contextmanager
def manual_created_at():
    """Let the seed set created_at on rows that normally stamp it themselves: a value
    already on the row is kept, an empty one still gets the time now."""
    from django.apps import apps

    patched = []
    for model in apps.get_models():
        for f in model._meta.concrete_fields:
            if getattr(f, "auto_now_add", False) and not getattr(f, "auto_now", False):

                def pre_save(instance, add, _f=f, _orig=f.pre_save):
                    value = getattr(instance, _f.attname)
                    return value if value is not None else _orig(instance, add)

                f.pre_save = pre_save
                patched.append(f)
    try:
        yield
    finally:
        for f in patched:
            del f.pre_save  # back to the class's own method


# --- Foods ------------------------------------------------------------------------------

G, S = Food.Basis.PER_100G, Food.Basis.PER_SERVING
# name: (basis, kcal, protein, carbs, fat, fibre, serving label, serving grams, flags)
FOODS = {
    "Porridge oats": (G, 375, 11, 60, 8, 9, "", None, ""),
    "Semi-skimmed milk": (G, 50, 3.6, 4.8, 1.8, 0, "", None, ""),
    "Banana": (S, 105, 1.3, 27, 0.4, 3.1, "1 medium banana", 118, ""),
    "Blueberries": (G, 57, 0.7, 14, 0.3, 2.4, "", None, ""),
    "Greek yoghurt 0%": (G, 57, 10, 3.6, 0.4, 0, "", None, ""),
    "Honey": (G, 304, 0.3, 82, 0, 0, "", None, ""),
    "Granola": (G, 450, 10, 64, 17, 7, "", None, ""),
    "Egg": (S, 78, 6.3, 0.6, 5.3, 0, "1 egg", 58, ""),
    "Wholemeal toast": (S, 95, 4.5, 16, 1.2, 2.8, "1 slice", 40, ""),
    "Butter": (G, 717, 0.9, 0.1, 81, 0, "", None, ""),
    "Peanut butter": (G, 600, 25, 15, 50, 6, "", None, ""),
    "Whey protein": (S, 120, 24, 3, 1.5, 0, "1 scoop", 30, ""),
    "Oat milk": (G, 46, 0.3, 6.6, 1.5, 0.8, "", None, ""),
    "Coffee with milk": (S, 35, 2, 3, 1.5, 0, "1 mug", 250, ""),
    "Chicken breast": (G, 165, 31, 0, 3.6, 0, "", None, ""),
    "Basmati rice": (G, 130, 2.7, 28, 0.3, 0.4, "", None, ""),
    "Basmati rice (dry)": (G, 350, 8, 78, 0.9, 1.3, "", None, "raw"),
    "Spaghetti (dry)": (G, 359, 12.5, 71, 1.5, 3, "", None, "raw"),
    "Pasta": (G, 158, 5.8, 31, 0.9, 1.8, "", None, ""),
    "Egg noodles": (G, 138, 4.5, 25, 2.1, 1.2, "", None, ""),
    "Beef mince 5%": (G, 137, 21.5, 0, 5.5, 0, "", None, ""),
    "Chopped tomatoes": (G, 22, 1.1, 3.5, 0.1, 0.9, "", None, ""),
    "Onion": (G, 40, 1.1, 9, 0.1, 1.7, "", None, ""),
    "Red pepper": (G, 31, 1, 6, 0.3, 2.1, "", None, ""),
    "Broccoli": (G, 34, 2.8, 7, 0.4, 2.6, "", None, ""),
    "Green beans": (G, 31, 1.8, 7, 0.1, 3.4, "", None, ""),
    "Sweet potato": (G, 86, 1.6, 20, 0.1, 3, "", None, ""),
    "Mixed salad": (G, 17, 1.2, 3, 0.2, 1.8, "", None, ""),
    "Sweetcorn": (G, 86, 3.2, 19, 1.2, 2.7, "", None, ""),
    "Kidney beans": (G, 105, 8, 15, 0.5, 6, "", None, ""),
    "Olive oil": (G, 884, 0, 0, 100, 0, "", None, ""),
    "Soy sauce": (G, 53, 8, 4.9, 0.6, 0.8, "", None, ""),
    "Chicken tikka sauce": (G, 95, 1.5, 8, 6, 1, "", None, "estimate"),
    "Mayonnaise": (G, 680, 1, 1, 75, 0, "", None, ""),
    "Tuna (tinned)": (G, 109, 25, 0, 1, 0, "", None, ""),
    "Salmon fillet": (S, 250, 25, 0, 16, 0, "1 fillet", 120, ""),
    "Ham": (G, 107, 18, 1.5, 3, 0, "", None, ""),
    "Cheddar": (G, 416, 25, 0.1, 35, 0, "", None, ""),
    "Feta": (G, 264, 14, 4, 21, 0, "", None, ""),
    "Hummus": (G, 300, 7, 12, 25, 6, "", None, ""),
    "Wrap": (S, 180, 5, 30, 4, 2, "1 wrap", 62, ""),
    "Naan bread": (S, 340, 10, 55, 8, 2.5, "1 naan", 130, ""),
    "Apple": (S, 95, 0.5, 25, 0.3, 4.4, "1 apple", 180, ""),
    "Protein bar": (S, 210, 20, 20, 7, 3, "1 bar", 60, ""),
    "Crisps": (S, 130, 1.5, 13, 8, 1, "1 bag", 25, ""),
    "Dark chocolate": (G, 550, 7, 45, 35, 10, "", None, ""),
    "Meal deal sandwich": (S, 420, 22, 42, 17, 3, "1 sandwich", 190, "estimate"),
    "Pizza (takeaway)": (S, 290, 12, 33, 12, 2, "1 slice", 110, "estimate"),
    "Burrito (takeaway)": (S, 780, 38, 85, 30, 9, "1 burrito", 400, "estimate"),
}
COOKED_FACTOR = {"Basmati rice (dry)": 2.5, "Spaghetti (dry)": 2.3}

# name: (servings, cooked grams, stars, [(food, grams, servings)], first month it appears)
RECIPES = {
    "Porridge": (
        1,
        None,
        4,
        [
            ("Porridge oats", 60, None),
            ("Semi-skimmed milk", 250, None),
            ("Banana", None, 1),
            ("Honey", 10, None),
        ],
        0,
    ),
    "Overnight oats": (
        1,
        None,
        4,
        [
            ("Porridge oats", 50, None),
            ("Greek yoghurt 0%", 150, None),
            ("Semi-skimmed milk", 100, None),
            ("Blueberries", 80, None),
        ],
        2,
    ),
    "Chicken rice bowl": (
        1,
        None,
        4,
        [
            ("Chicken breast", 150, None),
            ("Basmati rice", 220, None),
            ("Broccoli", 100, None),
            ("Soy sauce", 15, None),
            ("Olive oil", 5, None),
        ],
        0,
    ),
    "Spaghetti bolognese": (
        4,
        1900,
        5,
        [
            ("Spaghetti (dry)", 400, None),
            ("Beef mince 5%", 500, None),
            ("Chopped tomatoes", 800, None),
            ("Onion", 150, None),
            ("Olive oil", 15, None),
        ],
        0,
    ),
    "Chilli con carne": (
        4,
        2100,
        4,
        [
            ("Beef mince 5%", 500, None),
            ("Kidney beans", 400, None),
            ("Chopped tomatoes", 800, None),
            ("Onion", 150, None),
            ("Red pepper", 150, None),
            ("Basmati rice (dry)", 300, None),
            ("Olive oil", 10, None),
        ],
        1,
    ),
    "Chicken stir fry": (
        2,
        1000,
        4,
        [
            ("Chicken breast", 300, None),
            ("Egg noodles", 400, None),
            ("Red pepper", 150, None),
            ("Broccoli", 150, None),
            ("Soy sauce", 30, None),
            ("Olive oil", 15, None),
        ],
        0,
    ),
    "Chicken curry": (
        4,
        2000,
        5,
        [
            ("Chicken breast", 600, None),
            ("Chicken tikka sauce", 500, None),
            ("Onion", 150, None),
            ("Basmati rice (dry)", 300, None),
        ],
        3,
    ),
    "Tuna pasta salad": (
        2,
        700,
        3,
        [
            ("Pasta", 400, None),
            ("Tuna (tinned)", 200, None),
            ("Sweetcorn", 100, None),
            ("Mayonnaise", 40, None),
        ],
        0,
    ),
    "Protein shake": (
        1,
        None,
        3,
        [("Whey protein", None, 1), ("Oat milk", 300, None), ("Banana", None, 1)],
        0,
    ),
    "Salmon and sweet potato": (
        1,
        None,
        4,
        [
            ("Salmon fillet", None, 1),
            ("Sweet potato", 250, None),
            ("Green beans", 120, None),
            ("Olive oil", 5, None),
        ],
        5,
    ),
    "Chicken wraps": (
        2,
        None,
        4,
        [
            ("Wrap", None, 4),
            ("Chicken breast", 250, None),
            ("Mixed salad", 100, None),
            ("Hummus", 60, None),
            ("Feta", 50, None),
        ],
        8,
    ),
    "Cheese omelette": (
        1,
        None,
        3,
        [("Egg", None, 3), ("Cheddar", 30, None), ("Butter", 5, None)],
        0,
    ),
}
BATCH = ("Spaghetti bolognese", "Chilli con carne", "Chicken curry")
SHORT = {
    "Spaghetti bolognese": "spag bol",
    "Chilli con carne": "chilli",
    "Chicken curry": "curry",
    "Chicken stir fry": "stir fry",
    "Chicken rice bowl": "chicken rice bowl",
    "Salmon and sweet potato": "salmon with sweet potato and green beans",
}
RATING_NOTES = {
    5: ["Spot on.", "Best batch yet.", "Would make every week.", "Perfect for leftovers."],
    4: [
        "Good, a bit more seasoning next time.",
        "Solid.",
        "Nice, easy to make.",
        "Bit dry, more sauce next time.",
    ],
    3: ["Fine, nothing special.", "Too much mayo.", "Gets boring quickly.", "OK for a weekday."],
    2: ["Overcooked it.", "Too bland."],
}

# --- Gym --------------------------------------------------------------------------------

# (name, starting working weight kg or None for bodyweight, gain per training week,
#  reps range, plate step, working sets, main lift)
LIFTS = {
    "push": [
        ("Bench Press (Barbell)", 70, 0.30, (5, 8), 2.5, 4, True),
        ("Overhead Press (Barbell)", 42.5, 0.15, (6, 8), 2.5, 3, False),
        ("Incline Bench Press (Dumbbell)", 24, 0.10, (8, 10), 2, 3, False),
        ("Lateral Raise (Dumbbell)", 9, 0.03, (12, 15), 1, 3, False),
        ("Triceps Pushdown (Cable - Straight Bar)", 30, 0.10, (10, 12), 2.5, 3, False),
        ("Chest Fly (Cable)", 15, 0.05, (12, 15), 2.5, 3, False),
    ],
    "pull": [
        ("Deadlift (Barbell)", 130, 0.45, (3, 5), 5, 3, True),
        ("Pull Up", None, 0.08, (6, 9), 1, 3, False),
        ("Bent Over Row (Barbell)", 65, 0.22, (6, 8), 2.5, 3, False),
        ("Lat Pulldown (Cable)", 57.5, 0.18, (8, 10), 2.5, 3, False),
        ("Bicep Curl (Dumbbell)", 14, 0.05, (10, 12), 2, 3, False),
        ("Face Pull (Cable)", 22.5, 0.05, (12, 15), 2.5, 3, False),
    ],
    "legs": [
        ("Squat (Barbell)", 100, 0.45, (5, 6), 2.5, 4, True),
        ("Romanian Deadlift (Barbell)", 90, 0.28, (8, 10), 2.5, 3, False),
        ("Leg Press", 170, 0.8, (10, 12), 10, 3, False),
        ("Leg Extension (Machine)", 55, 0.15, (12, 15), 5, 3, False),
        ("Lying Leg Curl (Machine)", 42.5, 0.12, (10, 12), 2.5, 3, False),
        ("Standing Calf Raise (Machine)", 80, 0.2, (12, 15), 5, 3, False),
    ],
}
SPLIT_NAMES = {"push": "Push day", "pull": "Pull day", "legs": "Leg day", "cardio": "Cardio"}
SHORT_LIFT = {
    "Bench Press (Barbell)": "bench",
    "Overhead Press (Barbell)": "ohp",
    "Incline Bench Press (Dumbbell)": "incline db",
    "Lateral Raise (Dumbbell)": "lateral raises",
    "Triceps Pushdown (Cable - Straight Bar)": "pushdowns",
    "Chest Fly (Cable)": "cable flys",
    "Deadlift (Barbell)": "deadlift",
    "Pull Up": "pull ups",
    "Bent Over Row (Barbell)": "rows",
    "Lat Pulldown (Cable)": "pulldowns",
    "Bicep Curl (Dumbbell)": "db curls",
    "Face Pull (Cable)": "face pulls",
    "Squat (Barbell)": "squats",
    "Romanian Deadlift (Barbell)": "rdl",
    "Leg Press": "leg press",
    "Leg Extension (Machine)": "leg ext",
    "Lying Leg Curl (Machine)": "leg curls",
    "Standing Calf Raise (Machine)": "calf raises",
}


@dataclass
class TaskPlan:
    tracker: str
    instruction: str
    calls: list[tuple[str, dict, bool, str]] = field(default_factory=list)
    question: tuple[str, list[str], str | None] | None = None  # q, choices, answer
    status: str = Job.Status.DONE
    error: str = ""


class Seeder:
    def __init__(self, *, days: int, end: date, now: datetime, seed: int = 7, log=print):
        self.rng = random.Random(seed)
        self.days = days
        self.end = end
        self.now = now
        self.start = end - timedelta(days=days - 1)
        self.tz = ZoneInfo(settings.TIME_ZONE)
        self.log = log
        self.counts: dict[str, int] = {}
        self.foods: dict[str, Food] = {}
        self.recipes: dict[str, Food] = {}
        self.exercises: dict[str, ExerciseType] = {}
        self.last_amounts: dict[str, list[str]] = {}
        self.split_turn = 0
        self.trained_weeks: dict[str, float] = {}
        self.layoff_days = 0
        self.leftovers: list[tuple[str, int]] = []  # (recipe, portions left)
        self.alerts: list[Alert] = []
        self.tool_ids = 0

    # -- helpers --------------------------------------------------------------------------

    def weigh_ins(self) -> None:
        """A weekly weigh-in on the gym scales, drifting from about 86 kg to 82 kg."""
        rows, day = [], self.start
        total = max((self.end - self.start).days, 1)
        while day <= self.end:
            gone = (day - self.start).days / total
            kg = round(86 - 4 * gone + self.rng.uniform(-0.6, 0.6), 1)
            fat = round(kg * (0.24 - 0.03 * gone), 1)
            rows.append(
                WeighIn(
                    user=self.user,
                    measured_at=self.jitter(day, (7, 30), 40),
                    weight_kg=kg,
                    fat_kg=fat,
                    muscle_kg=round(kg * 0.42, 1),
                    water_pct=round(52 + 3 * gone, 1),
                    source=WeighIn.Source.TYPED,
                )
            )
            day += timedelta(days=7)
        WeighIn.objects.bulk_create(rows)
        self.bump("weigh-ins", len(rows))

    def nights(self) -> None:
        """Most nights, from Sleep as Android when remembered (about 4 nights in 5)."""
        rows, day = [], self.start + timedelta(days=1)
        while day <= self.end:
            if self.chance(0.8):
                woke = self.jitter(day, (6, 30), 70)
                asleep = self.jitter(day - timedelta(days=1), (22, 45), 100)
                if self.in_past(woke):
                    rows.append(
                        Night(user=self.user, asleep_at=asleep, woke_at=woke, source="device")
                    )
            day += timedelta(days=1)
        Night.objects.bulk_create(rows)
        self.bump("nights", len(rows))

    def step_days(self) -> None:
        """Steps from the phone in 15-minute buckets, as HC Webhook sends them: a quiet
        night, a morning and evening bump, and the walk itself on days out and about.
        Each day's total is the sum of its buckets."""
        from dagda.days import day_start
        from trackers.steps.models import StepBucket

        walks: dict = {}
        for a in Activity.objects.all():
            walks.setdefault(a.day, []).append(a)
        shape = [0, 0, 1, 6, 9, 5, 4, 6, 8, 6, 5, 6, 7, 6, 5, 6, 8, 5, 3, 2, 1, 0, 0, 0]
        buckets, totals, day = [], [], self.start
        while day <= self.end:
            first = day_start(day)
            scale = self.rng.uniform(55, 95)
            total = 0
            for q in range(96):
                at = first + timedelta(minutes=15 * q)
                if at > self.now:
                    break
                n = int(shape[q // 4] * scale * self.rng.uniform(0.3, 1.7) / 4)
                for a in walks.get(day, []):
                    if a.started_at <= at < a.started_at + timedelta(seconds=a.duration_s or 0):
                        n += self.rng.randint(1300, 1700)
                if n:
                    buckets.append(
                        StepBucket(
                            day=day,
                            start=at,
                            end=at + timedelta(minutes=15),
                            count=n,
                            external_key=f"hc:steps:{at.isoformat()}",
                        )
                    )
                    total += n
            if total:
                totals.append(StepDay(user=self.user, day=day, count=total, source="device"))
            day += timedelta(days=1)
        StepBucket.objects.bulk_create(buckets, batch_size=2000)
        StepDay.objects.bulk_create(totals)
        self.bump("step days", len(totals))

    def watch_sessions(self) -> None:
        """The watch at the gym over the last two months: weight machines for most
        sessions, often a stationary bike warm-up first."""
        from trackers.exercise.models import WatchSession

        rows = []
        since = self.now - timedelta(days=60)
        for w in Workout.objects.filter(started_at__gte=since):
            if not self.chance(0.8):
                continue
            length = timedelta(seconds=w.duration_seconds or 3600)
            start = w.started_at
            if self.chance(0.5):
                bike = timedelta(minutes=self.rng.randint(10, 20))
                rows.append(
                    WatchSession(
                        external_key=f"hc:demo-bike-{w.pk}",
                        kind="stationary bike",
                        started_at=start - bike,
                        ended_at=start - timedelta(minutes=1),
                        workout=w,
                    )
                )
            rows.append(
                WatchSession(
                    external_key=f"hc:demo-lift-{w.pk}",
                    kind="weights",
                    started_at=start,
                    ended_at=start + length,
                    workout=w,
                )
            )
        WatchSession.objects.bulk_create(rows)
        self.bump("watch sessions", len(rows))

    def drinks(self) -> None:
        """Measured containers and a day of glasses, bottles and mugs of tea."""
        sizes = {"glass": 300, "bottle": 750, "mug": 350, "big mug": 450}
        for name, ml in sizes.items():
            Container.objects.update_or_create(name=name, defaults={"ml": ml})
        by_name = {c.name: c for c in Container.objects.all()}
        rows, day = [], self.start
        while day <= self.end:
            for hour in sorted(self.rng.sample(range(8, 22), self.rng.randint(3, 7))):
                name = self.rng.choice(("glass", "glass", "bottle", "mug", "big mug"))
                when = self.jitter(day, (hour, 0), 50)
                if not self.in_past(when):
                    continue
                rows.append(
                    Drink(
                        user=self.user,
                        drunk_at=when,
                        ml=sizes[name],
                        kind="tea" if "mug" in name else "water",
                        container=by_name[name],
                        source=Drink.Source.TYPED,
                    )
                )
            day += timedelta(days=1)
        Drink.objects.bulk_create(rows)
        self.bump("drinks", len(rows))

    def stock(self) -> None:
        """Four weeks of a weekly shop and the week's use, for the Stock page: food and
        household things, a few with keep-at-least levels, one stock check."""
        from trackers.stock.models import Move, Section
        from trackers.stock.services import link_food

        sections = {s.name: s for s in Section.objects.all()}
        SHELF = {  # noqa: N806
            "semi-skimmed milk": 7,
            "egg": 21,
            "wholemeal bread": 5,
            "chicken breast": 3,
            "banana": 6,
            "chopped tomatoes": 700,
            "rolled oats": 300,
        }
        # name, kind, unit, pack size, pack label, section, keep at least, packs a shop,
        # used a week (in packs)
        plan = [
            ("semi-skimmed milk", "food", "ml", 2272, "bottle", "Dairy and eggs", 2272, 2, 1.8),
            ("egg", "food", "count", None, "", "Dairy and eggs", 6, 12, 10),
            ("wholemeal bread", "food", "count", None, "", "Bakery", 1, 1, 1),
            ("rolled oats", "food", "g", 1000, "bag", "Cupboard", 500, 1, 0.5),
            ("basmati rice", "food", "g", 1000, "bag", "Cupboard", None, 1, 0.4),
            ("chicken breast", "food", "g", 650, "pack", "Meat and fish", None, 2, 2),
            ("banana", "food", "count", None, "", "Fruit and veg", None, 6, 6),
            ("chopped tomatoes", "food", "count", None, "tin", "Cupboard", 2, 3, 2),
            ("olive oil", "food", "ml", 500, "bottle", "Cupboard", None, 0, 0.1),
            ("washing-up liquid", "household", "ml", 450, "bottle", "Household", None, 0, 0.2),
            ("toilet roll", "household", "count", None, "", "Toiletries", 4, 0, 2),
            ("bin bag", "household", "count", None, "", "Household", 5, 0, 3),
        ]
        moves = []
        first_shop = self.end - timedelta(days=27)
        for name, kind, unit, pack, label, section, keep, per_shop, per_week in plan:
            item = StockItem.objects.create(
                name=name,
                kind=kind,
                unit=unit,
                pack_size=pack,
                pack_label=label,
                section=sections[section],
                keep_at_least=keep,
            )
            item.shelf_days = SHELF.get(name)
            item.save(update_fields=["shelf_days"])
            link_food(item)
            size = pack or 1
            # Things not bought in the weekly shop start with a stock check.
            if per_shop == 0:
                start = {"olive oil": 0.6, "washing-up liquid": 1, "toilet roll": 9, "bin bag": 14}[
                    name
                ]
                moves.append(
                    Move(
                        item=item,
                        kind="checked",
                        amount=start * size,
                        at=self.at(first_shop, 10),
                        user=self.user,
                    )
                )
            for week in range(4):
                shop = first_shop + timedelta(days=7 * week)
                if per_shop:
                    moves.append(
                        Move(
                            item=item,
                            kind="bought",
                            amount=per_shop * size,
                            price_pence=self.rng.randint(80, 350),
                            at=self.at(shop, 11, 30),
                            user=self.user,
                        )
                    )
                # Counted things go one at a time on some days; weighed and poured
                # ones a little most days.
                for d in range(1, 7):
                    when = self.at(shop + timedelta(days=d), 19)
                    if not self.in_past(when):
                        continue
                    if unit == "count":
                        amount = sum(self.chance(per_week / 12) for _ in range(2))
                    else:
                        amount = round(per_week * size / 6)
                    if amount:
                        moves.append(
                            Move(item=item, kind="used", amount=amount, at=when, user=self.user)
                        )
        Move.objects.bulk_create(moves)
        self.bump("stock items", len(plan))
        self.bump("stock moves", len(moves))

    def events(self) -> None:
        """A calendar, from the start of the year to a month ahead: a haircut every five
        weeks, the dentist twice a year, Friday dinners now and then, a work trip, and
        Christmas. Typed in Dagda except a few made on the phone."""
        cal = Calendar.default()
        rows, day = [], self.start
        last = self.end + timedelta(days=30)

        from trackers.calendar.categories import get_or_make

        # Ben's categories are his own (8 Dec); these stand in for them
        also = {}

        def add(title, start, minutes, kind, location="", all_day=False, source="typed"):
            end = start + timedelta(minutes=minutes)
            kind, *more = [k.strip() for k in kind.split(",")]
            if more:  # in several categories (Ben, 8 Dec)
                also[len(rows)] = [get_or_make(k)[0] for k in more]
            rows.append(
                Event(
                    calendar=cal,
                    user=self.user,
                    title=title,
                    start=start,
                    end=end,
                    all_day=all_day,
                    category=get_or_make(kind)[0],
                    location=location,
                    source=source,
                )
            )

        haircut = self.start + timedelta(days=self.rng.randint(0, 34))
        dentist = self.start + timedelta(days=self.rng.randint(20, 120))
        while day <= last:
            if day == haircut:
                add("Haircut", self.at(day, 10, 30), 30, "Errands", "Barber on the corner")
                haircut += timedelta(days=35)
            if day == dentist:
                add("Dentist", self.at(day, 15, 0), 30, "Health", "Smile Dental")
                dentist += timedelta(days=182)
            if day.weekday() == 4 and self.chance(0.3):
                place = self.rng.choice(["Sam's", "the Crown", "Mum and Dad's", "Dishoom"])
                add(f"Dinner at {place}", self.at(day, 19, 0), 150, "Friends", source="phone")
            if day.weekday() == 1 and self.chance(0.15):
                add("Team meeting", self.at(day, 14, 0), 60, "Work")
            if (day.month, day.day) == (12, 25):
                add("Christmas Day", self.at(day, 0, 0), 24 * 60, "Family", all_day=True)
            day += timedelta(days=1)
        trip = self.end + timedelta(days=12)
        add("Leeds work trip", self.at(trip, 0, 0), 3 * 24 * 60, "Trips", all_day=True)
        # one that runs past midnight and one over several days (month view tape, Ben 8 Dec)
        fri = self.end + timedelta(days=(4 - self.end.weekday()) % 7 + 7)
        add(
            "Gig at the Brudenell",
            self.at(fri, 22, 0),
            4 * 60,
            "Gigs, Friends",
            "Brudenell Social",
        )
        conf = self.end + timedelta(days=(1 - self.end.weekday()) % 7 + 21)
        add("Design conference", self.at(conf, 9, 0), 56 * 60, "Work, Trips", "Manchester Central")
        # this week's ones in two and three categories, for the sticker looks
        thu = self.end + timedelta(days=(3 - self.end.weekday()) % 7)
        add("Leaving drinks", self.at(thu, 17, 30), 150, "Work, Friends", "The Crown")
        sat = thu + timedelta(days=2)
        add("Charity 5k", self.at(sat, 9, 30), 90, "Health, Friends, Work", "Roundhay Park")
        Event.objects.bulk_create(rows)
        for i, cats in also.items():
            Event.objects.get(uid=rows[i].uid).also.set(cats)
        self.bump("events", len(rows))

    def at(self, day: date, hh: int, mm: int = 0) -> datetime:
        return datetime.combine(day, time(hh % 24, mm), tzinfo=self.tz) + timedelta(days=hh // 24)

    def jitter(self, day: date, start: tuple[int, int], spread_min: int) -> datetime:
        base = self.at(day, *start)
        return base + timedelta(minutes=self.rng.randint(0, spread_min))

    def chance(self, p: float) -> bool:
        return self.rng.random() < p

    def bump(self, key: str, n: int = 1) -> None:
        self.counts[key] = self.counts.get(key, 0) + n

    def in_past(self, moment: datetime) -> bool:
        return moment < self.now

    def tool_id(self) -> str:
        self.tool_ids += 1
        return f"call_demo_{self.tool_ids:05d}"

    # -- break periods: a holiday in summer, a cold in winter, Christmas ------------------

    def away(self, day: date) -> str:
        offset = (day - self.start).days
        holiday = self.days * 0.62
        if holiday <= offset < holiday + 9:
            return "holiday"
        ill = self.days * 0.2
        if ill <= offset < ill + 6:
            return "ill"
        if day.month == 12 and 24 <= day.day <= 27:
            return "christmas"
        return ""

    # -- the run --------------------------------------------------------------------------

    def run(self) -> dict[str, int]:
        with transaction.atomic(), manual_created_at():
            self.setup()
            day = self.start
            while day <= self.end:
                self.seed_day(day)
                day += timedelta(days=1)
            self.step_days()
            self.watch_sessions()
            self.events()
            self.stock()
            self.recent_questions()
            Alert.objects.bulk_create(self.alerts)
            self.bump("alerts", len(self.alerts))
            # Only the newest few alerts are still unread.
            unread = Alert.objects.filter(in_bell=True).order_by("-created_at")[:3]
            Alert.objects.filter(pk__in=[a.pk for a in unread]).update(read=False)
        return self.counts

    def goals(self) -> None:
        """Goals held since the start of the demo year (the rest keep their defaults)."""
        from trackers.goals.models import Goal
        from trackers.goals.services import metric

        for key, value in {"kcal": 2200, "carbs": 240, "fat": 75, "active_min": 45}.items():
            m = metric(key)
            Goal.objects.create(metric=key, target=value, direction=m.direction, period=m.period)

    def setup(self) -> None:
        user_model = get_user_model()
        self.user = user_model.objects.create_user(
            username=DEMO_USERNAME, password=DEMO_PASSWORD, is_staff=True, is_superuser=True
        )
        Profile.objects.create(user=self.user, height_cm=180)
        self.goals()
        AlertPrefs.load()
        self.weigh_ins()
        self.drinks()
        self.nights()
        start_at = self.at(self.start, 9)
        self.phone, _ = Device.create_with_token("Phone", actions=[])
        Device.objects.filter(pk=self.phone.pk).update(
            created_at=start_at, last_used_at=self.now - timedelta(hours=3)
        )
        button, _ = Device.create_with_token("Kitchen button", allow_entries=False, actions=[])
        Device.objects.filter(pk=button.pk).update(created_at=start_at + timedelta(days=200))

        for name, (basis, kcal, p, c, f, fibre, label, grams, flags) in FOODS.items():
            food = Food(
                name=name,
                key=normalise_name(name),
                basis=basis,
                serving_label=label,
                serving_grams=grams,
                kcal=kcal,
                protein_g=p,
                carbs_g=c,
                fat_g=f,
                fibre_g=fibre,
                is_estimate="estimate" in flags,
                is_raw="raw" in flags,
                created_at=start_at,
            )
            food.save()
            self.foods[name] = food
        self.bump("foods", len(self.foods))
        for name, (servings, cooked, _stars, items, month) in RECIPES.items():
            recipe = Food(
                name=name,
                key=normalise_name(name),
                basis=S,
                serving_label="1 serving",
                is_recipe=True,
                recipe_servings=servings,
                cooked_grams=cooked,
                created_at=start_at + timedelta(days=month * 30),
            )
            totals = [0.0] * 5
            for food_name, grams, serv in items:
                n = self.foods[food_name].nutrition_for(grams=grams, servings=serv)
                for i, k in enumerate(("kcal", "protein_g", "carbs_g", "fat_g", "fibre_g")):
                    totals[i] += getattr(n, k)
            for i, k in enumerate(("kcal", "protein_g", "carbs_g", "fat_g", "fibre_g")):
                setattr(recipe, k, round(totals[i] / servings, 1))
            recipe.save()
            RecipeItem.objects.bulk_create(
                RecipeItem(recipe=recipe, food=self.foods[f], grams=g, servings=s)
                for f, g, s in items
            )
            self.recipes[name] = recipe
        self.bump("recipes", len(self.recipes))
        for split in LIFTS.values():
            for name, *_ in split:
                self.exercise(name)
        for name in ("Rowing Machine", "Treadmill", "Cycling (Indoor)"):
            self.exercise(name)

    def exercise(self, name: str) -> ExerciseType:
        if name not in self.exercises:
            self.exercises[name] = ExerciseType.objects.create(
                name=name, key=exercise_key(name), created_at=self.at(self.start, 9)
            )
        return self.exercises[name]

    def recipe_available(self, name: str, day: date) -> bool:
        return (day - self.start).days >= RECIPES[name][4] * 30

    # -- entries and jobs -----------------------------------------------------------------

    def entry(
        self,
        text: str,
        at: datetime,
        tasks: list[TaskPlan],
        *,
        source: str = Entry.Source.WEB,
        undone: bool = False,
        cancelled: bool = False,
    ) -> Entry:
        typed_at = at
        entry = Entry.objects.create(
            text=text,
            source=source,
            device=self.phone if source == Entry.Source.API else None,
            user=self.user,
            created_at=typed_at,
            undone_at=typed_at + timedelta(minutes=self.rng.randint(3, 50)) if undone else None,
            cancelled_at=typed_at + timedelta(seconds=self.rng.randint(8, 40))
            if cancelled
            else None,
        )
        self.bump("entries")
        clock = typed_at + timedelta(seconds=self.rng.randint(1, 6))
        analyse_end = clock + timedelta(seconds=self.rng.randint(6, 25))
        analyse = Job.objects.create(
            entry=entry,
            kind=Job.Kind.ANALYSE,
            status=Job.Status.DONE,
            attempts=1,
            started_at=clock,
            finished_at=analyse_end,
            created_at=typed_at,
            worker="worker-1",
            result=json.dumps(
                {
                    "tasks": [
                        {"id": i + 1, "tracker": t.tracker, "instruction": t.instruction}
                        for i, t in enumerate(tasks)
                    ]
                }
            ),
        )
        clock = analyse_end
        for i, task in enumerate(tasks):
            status = Job.Status.CANCELLED if cancelled else task.status
            started = clock + timedelta(seconds=self.rng.randint(1, 4))
            finished = started + timedelta(seconds=self.rng.randint(18, 110))
            if task.question and task.question[2] is not None:
                finished += timedelta(minutes=self.rng.randint(1, 40))  # waited on an answer
            job = Job.objects.create(
                entry=entry,
                kind=Job.Kind.TASK,
                parent=analyse,
                tracker=task.tracker,
                mode=Job.Mode.CHANGE,
                instruction=task.instruction,
                plan_ref=i + 1,
                status=status,
                attempts=3 if status == Job.Status.FAILED else 1,
                started_at=started,
                finished_at=None if status == Job.Status.NEEDS_INPUT else finished,
                cancelled_at=entry.cancelled_at if cancelled else None,
                created_at=analyse_end,
                worker="worker-1",
                result="Logged." if status == Job.Status.DONE else "",
                error=task.error,
            )
            task.job = job
            t = started
            for tool, args, ok, message in task.calls:
                t += timedelta(seconds=self.rng.randint(4, 30))
                ToolCallLog.objects.create(
                    job=job,
                    tool=tool,
                    arguments=args,
                    ok=ok,
                    message=message,
                    duration_ms=self.rng.randint(4, 60),
                    created_at=t,
                )
                self.bump("tool calls")
            if task.question:
                question, choices, answer = task.question
                t += timedelta(seconds=self.rng.randint(4, 20))
                call_id = self.tool_id()
                ToolCallLog.objects.create(
                    job=job,
                    tool="ask_user",
                    arguments={"question": question, "choices": choices[:-1]},
                    ok=True,
                    message=f"Asked: {question}",
                    duration_ms=3,
                    created_at=t,
                )
                Clarification.objects.create(
                    job=job,
                    question=question,
                    choices=choices,
                    tool_call_id=call_id,
                    status=Clarification.Status.OPEN
                    if answer is None
                    else Clarification.Status.ANSWERED,
                    answer=answer or "",
                    created_at=t,
                    answered_at=None if answer is None else t + timedelta(minutes=3),
                )
                self.bump("questions")
            if status == Job.Status.FAILED:
                for attempt in range(3):
                    LLMCallLog.objects.create(
                        job=job,
                        kind="chat",
                        request={"model": "qwen4", "note": "demo"},
                        error=task.error,
                        duration_ms=300000 if "timed out" in task.error else 1200,
                        created_at=started + timedelta(minutes=attempt * 5 + 5),
                    )
                self.alerts.append(
                    Alert(
                        text=f"A task failed: {task.instruction[:120]}",
                        level=Alert.Level.ERROR,
                        url=entry.get_absolute_url(),
                        kind="dagda.task_failed",
                        dedupe=f"job:{job.pk}",
                        read=True,
                        created_at=finished,
                    )
                )
            clock = finished
        return entry

    # -- a day ----------------------------------------------------------------------------

    def seed_day(self, day: date) -> None:
        away = self.away(day)
        weekday = day.weekday()
        gym = self.plan_gym(day, away)
        acts = self.plan_activities(day, away, gym)
        if away == "ill" or (away == "holiday" and not self.chance(0.25)):
            if away == "ill" and self.chance(0.5):
                self.meal(day, "breakfast", gym=False)
            for activity in acts:
                self.activity(day, activity)
            return
        if not self.chance(0.03):  # the odd day nothing gets logged
            self.meal(day, "breakfast", gym=bool(gym))
            if self.chance(0.92):
                walk = next((a for a in acts if a["slot"] == "lunch"), None)
                if walk and self.chance(0.25):
                    acts.remove(walk)
                    self.meal(day, "lunch", gym=bool(gym), with_walk=walk)
                else:
                    self.meal(day, "lunch", gym=bool(gym))
            if gym and self.in_past(gym["at"]):
                self.workout(day, gym)
                if self.chance(0.6):
                    self.meal(
                        day, "snack", gym=True, at=gym["end"] + timedelta(minutes=20), shake=True
                    )
            if self.chance(0.95):
                self.meal(day, "dinner", gym=bool(gym), weekday=weekday)
            for _ in range(self.rng.choice((0, 1, 1, 1, 2))):
                self.meal(day, "snack", gym=bool(gym))
        elif gym and self.in_past(gym["at"]):
            self.workout(day, gym)
        for activity in acts:
            self.activity(day, activity)
        if day.weekday() == 6 and self.chance(0.12):
            self.alerts.append(
                Alert(
                    text="Meal saved.",
                    read=True,
                    created_at=self.jitter(day, (20, 0), 120),
                )
            )

    # -- meals ----------------------------------------------------------------------------

    def meal(
        self,
        day: date,
        meal_type: str,
        *,
        gym: bool,
        at: datetime | None = None,
        shake: bool = False,
        weekday: int | None = None,
        with_walk=None,
    ) -> None:
        weekend = day.weekday() >= 5
        if at is None:
            at = {
                "breakfast": self.jitter(day, (9, 0) if weekend else (7, 0), 90),
                "lunch": self.jitter(day, (12, 15), 75),
                "dinner": self.jitter(day, (18, 30) if not gym else (19, 45), 80),
                "snack": self.jitter(day, self.rng.choice([(10, 30), (15, 30), (21, 0)]), 60),
            }[meal_type]
        if not self.in_past(at):
            return
        parts: list[tuple] = []  # ("dish", recipe, portion) or ("item", food, grams, servings)
        text = ""
        if meal_type == "breakfast":
            pick = self.rng.random()
            if pick < 0.42:
                parts.append(("dish", "Porridge", 1.0))
                text = self.rng.choice(
                    ["porridge for breakfast", "usual porridge", "porridge with banana and honey"]
                )
            elif pick < 0.58 and self.recipe_available("Overnight oats", day):
                parts.append(("dish", "Overnight oats", 1.0))
                text = "overnight oats for breakfast"
            elif pick < 0.78:
                eggs = self.rng.choice((2, 2, 3))
                parts += [
                    ("item", "Egg", None, eggs),
                    ("item", "Wholemeal toast", None, 2),
                    ("item", "Butter", 10, None),
                ]
                text = f"{eggs} scrambled eggs on 2 slices of toast"
            elif pick < 0.9 or not weekend:
                parts += [
                    ("item", "Greek yoghurt 0%", 200, None),
                    ("item", "Granola", 45, None),
                    ("item", "Blueberries", 80, None),
                ]
                text = "greek yoghurt with granola and blueberries, 200g yoghurt 45g granola"
            else:
                parts.append(("dish", "Cheese omelette", 1.0))
                text = "cheese omelette"
            if self.chance(0.6):
                parts.append(("item", "Coffee with milk", None, 1))
                text += " and a coffee"
        elif meal_type == "lunch":
            if self.leftovers and self.chance(0.75):
                name, left = self.leftovers[0]
                parts.append(("dish", name, 1 / RECIPES[name][0]))
                self.leftovers[0] = (name, left - 1)
                if left - 1 <= 0:
                    self.leftovers.pop(0)
                text = f"leftover {SHORT.get(name, name.lower())} for lunch"
            else:
                pick = self.rng.random()
                if pick < 0.3:
                    parts.append(("dish", "Chicken rice bowl", self.rng.choice((1, 1, 1.2))))
                    text = "chicken rice bowl for lunch"
                elif pick < 0.55 and not weekend:
                    parts += [("item", "Meal deal sandwich", None, 1), ("item", "Crisps", None, 1)]
                    text = "meal deal, chicken sandwich and crisps"
                elif pick < 0.72:
                    parts.append(("dish", "Tuna pasta salad", 0.5))
                    text = "tuna pasta salad"
                elif pick < 0.85 and self.recipe_available("Chicken wraps", day):
                    parts.append(("dish", "Chicken wraps", 0.5))
                    text = "2 chicken wraps"
                else:
                    parts += [
                        ("item", "Wholemeal toast", None, 2),
                        ("item", "Ham", 60, None),
                        ("item", "Cheddar", 30, None),
                    ]
                    text = "ham and cheese sandwich, 60g ham 30g cheddar"
            if self.chance(0.3):
                parts.append(("item", "Apple", None, 1))
                text += " and an apple"
        elif meal_type == "dinner":
            weekday = day.weekday() if weekday is None else weekday
            options = ["Chicken stir fry", "Chicken rice bowl", "Salmon and sweet potato"]
            options = [o for o in options if self.recipe_available(o, day)]
            if weekday == 6 or (weekday == 2 and self.chance(0.4)):
                batch = [b for b in BATCH if self.recipe_available(b, day)]
                name = batch[(day.toordinal() // 7) % len(batch)]
                parts.append(("dish", name, 1 / RECIPES[name][0]))
                self.leftovers.append((name, int(RECIPES[name][0]) - 1))
                self.leftovers = self.leftovers[-2:]
                text = f"made a big batch of {SHORT.get(name, name.lower())}, had one portion"
            elif weekday in (4, 5) and self.chance(0.45):
                if self.chance(0.6):
                    slices = self.rng.choice((3, 4, 4, 5))
                    parts.append(("item", "Pizza (takeaway)", None, slices))
                    text = f"{slices} slices of takeaway pizza"
                else:
                    parts.append(("item", "Burrito (takeaway)", None, 1))
                    text = "burrito from the takeaway place"
            elif self.leftovers and self.chance(0.4):
                name, left = self.leftovers.pop(0)
                parts.append(("dish", name, 1 / RECIPES[name][0]))
                if left > 1:
                    self.leftovers.insert(0, (name, left - 1))
                text = f"rest of the {SHORT.get(name, name.lower())} for dinner"
            else:
                name = self.rng.choice(options)
                portion = 0.5 if name == "Chicken stir fry" else 1.0
                if name == "Chicken stir fry" and self.chance(0.3):
                    portion = 1.0
                parts.append(("dish", name, portion))
                text = f"{SHORT.get(name, name.lower())} for dinner"
                if name == "Chicken stir fry":
                    text = "whole pan of stir fry" if portion == 1 else "half the stir fry"
        else:  # snack
            if shake:
                parts.append(("dish", "Protein shake", 1.0))
                text = "protein shake after the gym"
            else:
                pick = self.rng.random()
                if pick < 0.25:
                    parts.append(("item", "Banana", None, 1))
                    text = "banana"
                elif pick < 0.45:
                    parts.append(("item", "Protein bar", None, 1))
                    text = "protein bar"
                elif pick < 0.6:
                    parts.append(("item", "Apple", None, 1))
                    text = "an apple"
                elif pick < 0.75:
                    g = self.rng.choice((20, 25, 30, 40))
                    parts.append(("item", "Dark chocolate", g, None))
                    text = f"{g}g dark chocolate"
                elif pick < 0.88:
                    parts.append(("item", "Crisps", None, 1))
                    text = "bag of crisps"
                else:
                    parts += [
                        ("item", "Wholemeal toast", None, 1),
                        ("item", "Peanut butter", 20, None),
                    ]
                    text = "toast with peanut butter, about 20g"
        self.log_meal(day, meal_type, at, parts, text, with_walk=with_walk)

    def log_meal(self, day, meal_type, at, parts, text, *, with_walk=None):
        typed = at + timedelta(minutes=self.rng.choice((2, 5, 10, 20, 45, 90)))
        if not self.in_past(typed):
            typed = at
        # Rare outcomes, more of them in the last few weeks so they show on History.
        recent = (self.end - day).days < 21
        roll = self.rng.random()
        fail = roll < (0.03 if recent else 0.008)
        cancel = not fail and roll < (0.045 if recent else 0.013)
        undo = not fail and not cancel and roll < (0.06 if recent else 0.018)
        question = None
        dish = next((p for p in parts if p[0] == "dish"), None)
        if dish and dish[1] in ("Chicken rice bowl", "Chicken stir fry") and self.chance(0.25):
            past = self.last_amounts.get(dish[1], [])
            choices = [*past[-2:], "Use your best estimate"]
            if dish[1] == "Chicken stir fry":
                q = "How much of the stir fry did you have?"
                answer = self.rng.choice(["Half the pan", "Use your best estimate"])
                self.last_amounts.setdefault(dish[1], []).append("Half the pan")
            else:
                q = (
                    "Was this your saved Chicken rice bowl (150 g chicken, 220 g rice, "
                    "100 g broccoli)? How much rice?"
                )
                answer = self.rng.choice(["220 g, same as the recipe", "250 g"])
                self.last_amounts.setdefault(dish[1], []).append(answer)
            question = (q, choices, answer)

        def plans(failing: bool) -> list[TaskPlan]:
            calls = [("find_recipes", {"query": text[:40]}, True, "Found saved recipes.")]
            if not failing:
                calls.append(
                    ("log_meal", {"meal_type": meal_type, "date": day.isoformat()}, True, "Logged.")
                )
            found = [
                TaskPlan(
                    "meals",
                    f"Log {meal_type}: {text}",
                    calls=calls,
                    question=question,
                    status=Job.Status.FAILED if failing else Job.Status.DONE,
                    error="brigit timed out after 300 s (3 tries)." if failing else "",
                )
            ]
            if with_walk:
                found.append(self.activity_task(with_walk))
            return found

        said = f"{text}, then {with_walk['text']}" if with_walk else text
        if cancel or undo:
            # A slip, then the entry typed again properly: one sent half-typed and
            # cancelled, or one that logged to the wrong day and was undone.
            slip = said[: max(6, len(said) // 2)] if cancel else f"{said} yesterday"
            self.entry(slip, typed, plans(False), undone=undo, cancelled=cancel)
            typed += timedelta(minutes=self.rng.randint(1, 8))
            if not self.in_past(typed):
                return
        tasks = plans(fail)
        entry = self.entry(said, typed, tasks)
        if with_walk:
            self.save_activity(with_walk, entry, tasks[-1].job)
        if not fail:
            self.log_meal_records(day, meal_type, at, parts, entry, tasks[0].job)

    def log_meal_records(self, day, meal_type, at, parts, entry, job=None):
        meal = Meal.objects.create(
            user=self.user,
            date=day,
            meal_type=meal_type,
            time=at.timetz().replace(tzinfo=None),
            source_entry=entry,
            created_at=at,
        )
        self.bump("meals")
        items = []
        for part in parts:
            if part[0] == "dish":
                _, name, portion = part
                recipe = self.recipes[name]
                share = portion  # of the whole recipe
                dish = Dish.objects.create(meal=meal, name=name, recipe=recipe, portion=share)
                self.bump("dishes")
                for ing in recipe.ingredients.all():
                    grams = round(ing.grams * share, 1) if ing.grams is not None else None
                    serv = round(ing.servings * share, 2) if ing.servings is not None else None
                    cooked = None
                    if ing.food.is_raw and grams:
                        cooked = round(grams * COOKED_FACTOR.get(ing.food.name, 2.4))
                    items.append(
                        MealItem(
                            meal=meal,
                            dish=dish,
                            food=ing.food,
                            grams=grams,
                            servings=serv,
                            cooked_grams=cooked,
                            source_entry=entry,
                            source_job=job,
                        )
                    )
                if self.chance(0.06) and self.in_past(at + timedelta(hours=1)):
                    self.rate(recipe, dish, at + timedelta(minutes=self.rng.randint(30, 180)))
            else:
                _, name, grams, serv = part
                items.append(
                    MealItem(
                        meal=meal,
                        food=self.foods[name],
                        grams=grams,
                        servings=serv,
                        source_entry=entry,
                        source_job=job,
                    )
                )
        MealItem.objects.bulk_create(items)
        self.bump("meal items", len(items))

    def rate(self, recipe: Food, dish: Dish | None, at: datetime) -> None:
        base = RECIPES[recipe.name][2]
        stars = max(2, min(5, base + self.rng.choice((-1, 0, 0, 0, 1))))
        RecipeRating.objects.create(
            recipe=recipe,
            stars=stars,
            notes=self.rng.choice(RATING_NOTES[stars]),
            dish=dish,
            created_at=at,
        )
        self.bump("ratings")

    # -- gym ------------------------------------------------------------------------------

    def plan_gym(self, day: date, away: str) -> dict | None:
        if away:
            self.layoff_days += 1
            return None
        p = {0: 0.8, 1: 0.65, 2: 0.25, 3: 0.75, 4: 0.5, 5: 0.55, 6: 0.15}[day.weekday()]
        if not self.chance(p):
            self.layoff_days += 1
            return None
        if day.weekday() == 2 and self.chance(0.5):
            split = "cardio"
        else:
            split = ("push", "pull", "legs")[self.split_turn % 3]
            self.split_turn += 1
        weekend = day.weekday() >= 5
        start = self.jitter(day, (10, 0) if weekend else (17, 30), 100)
        layoff, self.layoff_days = self.layoff_days, 0
        return {"split": split, "at": start, "layoff": layoff}

    def working_weight(self, lift, split: str, layoff: int) -> float | None:
        name, start, gain, _reps, step, _sets, _main = lift
        weeks = self.trained_weeks.get(name, 0.0)
        if layoff >= 7:
            weeks = max(0.0, weeks - layoff / 7 * 1.5)  # lost a little over a break
        self.trained_weeks[name] = weeks + 1 / 1.1  # roughly once a week per split
        if start is None:
            return None
        wobble = self.rng.choice((-1, 0, 0, 0, 0, 1)) * step
        raw = start + gain * weeks + wobble
        return max(step, round(raw / step) * step)

    def workout(self, day: date, plan: dict) -> None:
        split, at = plan["split"], plan["at"]
        blocks: list[tuple[str, list[dict]]] = []
        if split == "cardio":
            row_s = int(500 - min(40, self.trained_weeks.get("row", 0) * 1.2))
            self.trained_weeks["row"] = self.trained_weeks.get("row", 0) + 1
            blocks.append(
                (
                    "Rowing Machine",
                    [{"distance_m": 2000.0, "duration_s": row_s + self.rng.randint(-8, 12)}],
                )
            )
            km = self.rng.choice((3, 4, 5))
            blocks.append(
                (
                    "Treadmill",
                    [{"distance_m": km * 1000.0, "duration_s": km * self.rng.randint(320, 350)}],
                )
            )
            if self.chance(0.4):
                blocks.append(
                    (
                        "Cycling (Indoor)",
                        [{"distance_m": None, "duration_s": 60 * self.rng.choice((15, 20))}],
                    )
                )
        else:
            lifts = LIFTS[split]
            chosen = [lifts[0]] + self.rng.sample(lifts[1:], self.rng.choice((3, 4, 4)))
            chosen.sort(key=lambda lift: lifts.index(lift))
            for lift in chosen:
                name, start, gain, (lo, hi), step, n_sets, main = lift
                weight = self.working_weight(lift, split, plan["layoff"])
                sets = []
                if main and weight:
                    for frac, reps in ((0.5, 8), (0.7, 5)):
                        sets.append(
                            {
                                "kind": Set.Kind.WARMUP,
                                "reps": reps,
                                "weight_kg": max(20.0, round(weight * frac / step) * step),
                            }
                        )
                for i in range(n_sets):
                    if start is None:  # bodyweight: reps grow instead
                        base = lo + self.trained_weeks.get(name, 0) * gain
                        reps = max(3, int(base + self.rng.randint(-1, 1) - i))
                        sets.append({"kind": Set.Kind.NORMAL, "reps": reps, "weight_kg": None})
                        continue
                    reps = self.rng.randint(lo, hi) - (1 if i == n_sets - 1 else 0)
                    kind = (
                        Set.Kind.FAILURE
                        if i == n_sets - 1 and self.chance(0.08)
                        else (Set.Kind.NORMAL)
                    )
                    sets.append({"kind": kind, "reps": max(1, reps), "weight_kg": weight})
                if main and weight and self.chance(0.12):
                    # A heavy top single, where the records come from.
                    sets.append(
                        {
                            "kind": Set.Kind.NORMAL,
                            "reps": self.rng.choice((1, 2, 3)),
                            "weight_kg": weight + step * self.rng.choice((3, 4, 5)),
                        }
                    )
                if name.startswith("Triceps") and self.chance(0.2):
                    sets.append(
                        {
                            "kind": Set.Kind.DROP,
                            "reps": 12,
                            "weight_kg": max(step, weight - 2 * step),
                        }
                    )
                blocks.append((name, sets))
            if self.chance(0.25):
                blocks.append(
                    (
                        "Rowing Machine",
                        [{"distance_m": 1000.0, "duration_s": self.rng.randint(225, 250)}],
                    )
                )
        n_sets = sum(len(s) for _, s in blocks)
        duration = (
            (n_sets * self.rng.randint(140, 190) + 600)
            if split != "cardio"
            else (sum(s["duration_s"] for _, ss in blocks for s in ss) + 600)
        )
        end = at + timedelta(seconds=duration)
        plan["end"] = end
        if not self.in_past(end):
            return
        typed = self.chance(0.25) or (self.end - day).days < 10 and self.chance(0.5)
        entry = job = None
        name = SPLIT_NAMES[split]
        if typed:
            text = self.workout_text(split, blocks)
            ask = self.chance(0.4)
            question = None
            if ask:
                question = (
                    "How long was the session?",
                    ["About an hour", "75 min", "Leave it blank"],
                    self.rng.choice(["About an hour", "75 min", "Leave it blank"]),
                )
                if question[2] == "Leave it blank":
                    duration = None
            task = TaskPlan(
                "exercise",
                f"Log a {name.lower()} workout: {text[:80]}",
                calls=[
                    ("find_workouts", {"days": 14}, True, "Found recent workouts."),
                    ("log_workout", {"name": name}, True, f"Logged {name}."),
                ],
                question=question,
            )
            entry = self.entry(text, end + timedelta(minutes=self.rng.randint(5, 60)), [task])
            job = task.job
        workout = Workout.objects.create(
            user=self.user,
            name=name,
            started_at=at,
            duration_seconds=duration,
            source=Source.TYPED if typed else Source.STRONG,
            source_entry=entry,
            external_key=None if typed else f"demo:{at:%Y-%m-%d %H:%M}:{name}",
            created_at=end,
        )
        self.bump("workouts")
        set_rows = []
        for order, (ex_name, sets) in enumerate(blocks, start=1):
            we = WorkoutExercise.objects.create(
                workout=workout, exercise=self.exercise(ex_name), order=order
            )
            for j, s in enumerate(sets, start=1):
                set_rows.append(
                    Set(
                        workout_exercise=we,
                        order=j,
                        kind=s.get("kind", Set.Kind.NORMAL),
                        reps=s.get("reps"),
                        weight_kg=s.get("weight_kg"),
                        distance_m=s.get("distance_m"),
                        duration_s=s.get("duration_s"),
                        source_entry=entry,
                        source_job=job,
                        external_key=None if typed else f"{workout.external_key}:{order}:{j}",
                    )
                )
        Set.objects.bulk_create(set_rows)
        self.bump("sets", len(set_rows))
        if plan["layoff"] >= 5:
            self.alerts.append(
                Alert(
                    text=f"No workout for {plan['layoff']} days.",
                    kind="exercise.no_workout",
                    dedupe=f"{day - timedelta(days=1)}",
                    push=Alert.Push.SENT,
                    read=True,
                    created_at=at - timedelta(hours=self.rng.randint(14, 30)),
                )
            )

    def workout_text(self, split: str, blocks) -> str:
        if split == "cardio":
            bits = []
            for name, sets in blocks:
                s = sets[0]
                mins, secs = divmod(s["duration_s"], 60)
                if s["distance_m"]:
                    bits.append(f"{name.lower()} {s['distance_m'] / 1000:g}k in {mins}:{secs:02d}")
                else:
                    bits.append(f"{name.lower()} {mins} min")
            return "cardio at the gym: " + ", ".join(bits)
        bits = []
        for name, sets in blocks:
            work = [s for s in sets if s.get("kind") != Set.Kind.WARMUP]
            if not work:
                continue
            if work[0].get("distance_m"):
                mins, secs = divmod(work[0]["duration_s"], 60)
                bits.append(f"row 1k {mins}:{secs:02d}")
                continue
            short = SHORT_LIFT.get(name, name.lower())
            w = work[0]["weight_kg"]
            reps = "/".join(str(s["reps"]) for s in work)
            bits.append(f"{short} {w:g}kg {reps}" if w else f"{short} {reps}")
        return f"{SPLIT_NAMES[split].lower()}: " + ", ".join(bits)

    # -- out and about --------------------------------------------------------------------

    def plan_activities(self, day: date, away: str, gym: dict | None) -> list[dict]:
        rng, weekday, month = self.rng, day.weekday(), day.month
        summer = 4 <= month <= 9
        acts: list[dict] = []

        def walk(slot, at, mins, pace=(11.0, 12.8)):
            km = round(mins / rng.uniform(*pace), 2)
            acts.append(
                {
                    "kind": "walk",
                    "slot": slot,
                    "at": at,
                    "min": mins,
                    "km": km,
                    "text": self.rng.choice(
                        [f"{mins} min walk", f"walked {km:.1f}k", f"walk, {mins} mins"]
                    ),
                }
            )

        if away == "ill":
            return acts
        if away == "holiday":
            for _ in range(rng.choice((1, 2))):
                if rng.random() < 0.5:
                    km = round(rng.uniform(9, 17), 1)
                    acts.append(
                        {
                            "kind": "hike",
                            "slot": "day",
                            "at": self.jitter(day, (9, 30), 90),
                            "min": int(km * rng.uniform(14, 17)),
                            "km": km,
                            "effort": "hard",
                            "text": f"hiked {km}km along the coast path",
                        }
                    )
                else:
                    mins = rng.randint(120, 300)
                    acts.append(
                        {
                            "kind": "out and about",
                            "slot": "day",
                            "min": mins,
                            "km": None,
                            "at": self.jitter(day, (11, 0), 120),
                            "effort": "easy",
                            "text": f"out and about in town for {mins // 60} hours",
                        }
                    )
            return acts
        if weekday < 5:
            if rng.random() < 0.4:
                walk("lunch", self.jitter(day, (12, 45), 30), rng.choice((20, 25, 30, 35, 40)))
            if rng.random() < 0.15 and not gym:
                walk("evening", self.jitter(day, (19, 0), 90), rng.choice((30, 40, 45, 60)))
            if rng.random() < 0.06 and not gym:
                mins = rng.choice((60, 75, 90, 100))
                acts.append(
                    {
                        "kind": "bouldering",
                        "slot": "evening",
                        "km": None,
                        "min": mins,
                        "at": self.jitter(day, (18, 30), 30),
                        "effort": "hard",
                        "text": f"bouldering for {mins} mins",
                    }
                )
        else:
            if weekday == 5 and rng.random() < 0.3:
                secs = int(5 * rng.uniform(310, 345) - (day - self.start).days * 0.15)
                acts.append(
                    {
                        "kind": "run",
                        "slot": "morning",
                        "km": 5.0,
                        "min": secs / 60,
                        "at": self.at(day, 9),
                        "effort": "hard",
                        "text": f"parkrun {secs // 60}:{secs % 60:02d}",
                    }
                )
            if rng.random() < 0.4:
                walk("day", self.jitter(day, (14, 0), 180), rng.choice((45, 60, 75, 90, 120)))
            if rng.random() < (0.18 if summer else 0.05):
                km = round(rng.uniform(20, 55), 1)
                speed = rng.uniform(18, 24)
                acts.append(
                    {
                        "kind": "bike ride",
                        "slot": "day",
                        "km": km,
                        "min": round(km / speed * 60),
                        "at": self.jitter(day, (10, 0), 120),
                        "effort": rng.choice(["moderate", "hard"]),
                        "text": f"bike ride {km:g}km",
                    }
                )
            if rng.random() < 0.06:
                km = round(rng.uniform(8, 16), 1)
                acts.append(
                    {
                        "kind": "hike",
                        "slot": "day",
                        "km": km,
                        "min": int(km * rng.uniform(14, 17)),
                        "at": self.jitter(day, (9, 0), 60),
                        "effort": "hard",
                        "text": f"hike up in the hills, {km}km",
                    }
                )
            if rng.random() < 0.12:
                mins = rng.randint(120, 240)
                acts.append(
                    {
                        "kind": "out and about",
                        "slot": "day",
                        "km": None,
                        "min": mins,
                        "at": self.jitter(day, (11, 0), 120),
                        "effort": "easy",
                        "text": f"out and about in town most of the afternoon, "
                        f"about {mins // 60} hours",
                    }
                )
            if rng.random() < 0.015:
                acts.append(
                    {
                        "kind": "bubble football",
                        "slot": "day",
                        "km": None,
                        "min": 60,
                        "at": self.jitter(day, (14, 0), 120),
                        "effort": "hard",
                        "text": "bubble football for an hour",
                    }
                )
            if 3 <= month <= 9 and rng.random() < 0.08:
                mins = rng.choice((60, 90, 120))
                acts.append(
                    {
                        "kind": "gardening",
                        "slot": "day",
                        "km": None,
                        "min": mins,
                        "at": self.jitter(day, (15, 0), 120),
                        "effort": "moderate",
                        "text": f"gardening for {mins} mins",
                    }
                )
        return acts

    def activity_task(self, act: dict) -> TaskPlan:
        question = None
        if act["kind"] == "walk" and self.chance(0.1):
            question = (
                "How long was the walk?",
                ["30 min, like last time", "Use your best estimate"],
                "30 min, like last time",
            )
        return TaskPlan(
            "activity",
            f"Log the activity: {act['text']}",
            calls=[
                ("find_activities", {"kind": act["kind"], "days": 30}, True, "Found."),
                ("log_activity", {"kind": act["kind"]}, True, f"Logged {act['kind']}."),
            ],
            question=question,
        )

    def activity(self, day: date, act: dict) -> None:
        end = act["at"] + timedelta(minutes=act["min"])
        if not self.in_past(end):
            return
        if self.chance(0.15) and act["kind"] in ("walk", "run", "bike ride"):
            self.save_activity(act, None, None, device=True)
            return
        task = self.activity_task(act)
        fail = self.chance(0.01)
        if fail:
            task.status, task.error = (
                Job.Status.FAILED,
                "brigit's reply wasn't valid JSON (3 tries).",
            )
        source = Entry.Source.API if self.chance(0.2) else Entry.Source.WEB
        entry = self.entry(
            act["text"], end + timedelta(minutes=self.rng.randint(2, 90)), [task], source=source
        )
        if not fail:
            self.save_activity(act, entry, task.job)

    def save_activity(self, act: dict, entry, job, *, device: bool = False) -> None:
        only_time = act["kind"] == "walk" and act["km"] and not device and self.chance(0.2)
        Activity.objects.create(
            user=self.user,
            kind=act["kind"],
            started_at=act["at"],
            duration_s=int(act["min"] * 60),
            distance_m=act["km"] * 1000 if act["km"] else None,
            distance_estimated=bool(only_time),
            effort=act.get("effort", "easy" if act["kind"] == "walk" else "moderate"),
            source=Activity.Source.DEVICE if device else Activity.Source.TYPED,
            source_entry=entry,
            source_job=job,
            external_key=f"demo:{act['at']:%Y%m%d%H%M}:{act['kind']}" if device else None,
            created_at=act["at"] + timedelta(minutes=act["min"]),
        )
        self.bump("activities")

    # -- the newest entries: questions still waiting -------------------------------------

    def recent_questions(self) -> None:
        at = self.now - timedelta(minutes=35)
        # A task question, with the conversation saved so answering it carries on.
        task = TaskPlan(
            "meals",
            "Log dinner: stir fry",
            calls=[
                (
                    "find_recipes",
                    {"query": "stir fry"},
                    True,
                    "Chicken stir fry (saved recipe, 2 servings).",
                )
            ],
            question=(
                "Was this your saved Chicken stir fry (300 g chicken, 400 g noodles, "
                "peppers, broccoli)? How much did you have?",
                ["Half the pan", "The whole pan", "Use your best estimate"],
                None,
            ),
            status=Job.Status.NEEDS_INPUT,
        )
        entry = self.entry("stir fry for dinner", at, [task])
        self.save_conversation(task.job)
        self.alerts.append(
            Alert(
                text=f"brigit asks: {task.job.clarifications.get().question[:200]}",
                url=entry.get_absolute_url(),
                kind="dagda.question",
                dedupe=f"q{task.job.clarifications.get().pk}",
                push=Alert.Push.SENT,
                in_bell=False,
                read=True,
                created_at=at + timedelta(minutes=2),
            )
        )
        # An entry brigit couldn't read at all: answering re-reads it with the answer.
        at2 = self.now - timedelta(minutes=12)
        unclear = Entry.objects.create(text="the usual", user=self.user, created_at=at2)
        job = Job.objects.create(
            entry=unclear,
            kind=Job.Kind.ANALYSE,
            status=Job.Status.NEEDS_INPUT,
            attempts=1,
            started_at=at2 + timedelta(seconds=3),
            created_at=at2,
            worker="worker-1",
        )
        from agent import prompts

        Clarification.objects.create(
            job=job,
            question=prompts.UNCLEAR_QUESTION.format(text="the usual"),
            choices=["Porridge for breakfast", "Chicken rice bowl for lunch"],
            created_at=at2 + timedelta(seconds=20),
        )
        self.bump("entries")
        self.bump("questions", 2)

    def save_conversation(self, job: Job) -> None:
        """The messages brigit would have had when it asked, so an answer resumes it."""
        from agent import prompts, runner
        from agent.contract import ToolContext
        from agent.registry import registry

        clar = job.clarifications.get()
        try:
            tracker = registry.get(job.tracker)
            ctx = ToolContext(now=timezone.localtime(self.now), entry=job.entry, job=job)
            messages = [
                {
                    "role": "system",
                    "content": prompts.task_system(
                        name=tracker.name,
                        mode=job.mode,
                        guidance=tracker.guidance_for(job.mode),
                        fallback=tracker.fallback_choice,
                        fallback_rule=tracker.fallback_rule,
                    ),
                },
                {
                    "role": "user",
                    "content": prompts.task_user(
                        now_text=runner._now_text(job.entry.created_at),
                        message=job.entry.text,
                        instruction=job.instruction,
                        mode=job.mode,
                        context=tracker.context(ctx),
                        earlier="",
                    ),
                },
            ]
        except Exception:  # noqa: BLE001 - a prompt change must not break the seed
            messages = [{"role": "user", "content": job.entry.text}]
        messages += [
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {
                        "id": "call_demo_find",
                        "type": "function",
                        "function": {"name": "find_recipes", "arguments": '{"query": "stir fry"}'},
                    }
                ],
            },
            {
                "role": "tool",
                "tool_call_id": "call_demo_find",
                "content": json.dumps({"ok": True, "message": "Chicken stir fry (saved recipe)."}),
            },
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {
                        "id": clar.tool_call_id,
                        "type": "function",
                        "function": {
                            "name": "ask_user",
                            "arguments": json.dumps(
                                {"question": clar.question, "choices": clar.choices[:-1]}
                            ),
                        },
                    }
                ],
            },
        ]
        job.messages = messages
        job.save(update_fields=["messages"])


def tables_with_data() -> list[str]:
    """Names of the guarded tables that already hold rows."""
    return [str(m._meta.verbose_name_plural) for m in GUARDED if m.objects.exists()]


def seed(days: int = 365, end: date | None = None, seed: int = 7, log=print) -> dict[str, int]:
    from dagda import days as dagda_days

    now = timezone.now()
    end = end or dagda_days.today(now)
    return Seeder(days=days, end=end, now=now, seed=seed, log=log).run()
