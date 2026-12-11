"""Copy the goal numbers from Settings (journal.Profile) into goals that hold since the
start, before journal 0027 drops the Profile fields."""

from django.db import migrations

# Profile field -> (metric, direction, period); directions as Ben chose on 11 Dec.
FIELDS = {
    "kcal_target": ("kcal", "at_most", "day"),
    "protein_target_g": ("protein", "at_least", "day"),
    "carbs_target_g": ("carbs", "at_most", "day"),
    "fat_target_g": ("fat", "at_most", "day"),
    "steps_goal": ("steps", "at_least", "day"),
    "active_min_goal": ("active_min", "at_least", "day"),
    "kcal_burned_goal": ("kcal_burned", "at_least", "day"),
    "gym_visits_goal": ("gym_visits", "at_least", "week"),
    "water_goal_ml": ("water", "at_least", "day"),
    "sleep_goal_h": ("sleep", "at_least", "day"),
}


def forwards(apps, schema_editor):
    Profile = apps.get_model("journal", "Profile")
    Goal = apps.get_model("goals", "Goal")
    profile = Profile.objects.order_by("-updated_at").first()  # Dagda is single-user
    if profile is None or Goal.objects.exists():
        return
    for field, (metric, direction, period) in FIELDS.items():
        Goal.objects.create(
            metric=metric,
            target=float(getattr(profile, field)),
            direction=direction,
            period=period,
        )


def backwards(apps, schema_editor):
    Profile = apps.get_model("journal", "Profile")
    Goal = apps.get_model("goals", "Goal")
    current = {g.metric: g.target for g in Goal.objects.filter(ends_on__isnull=True)}
    for profile in Profile.objects.all():
        for field, (metric, _, _) in FIELDS.items():
            if metric in current:
                value = current[metric]
                setattr(profile, field, value if field == "sleep_goal_h" else round(value))
        profile.save()


class Migration(migrations.Migration):
    dependencies = [
        ("goals", "0001_initial"),
        ("journal", "0026_shop_source"),
    ]

    operations = [migrations.RunPython(forwards, backwards)]
