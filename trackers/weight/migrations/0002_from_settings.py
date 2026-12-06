"""Phase 6: the Settings body weight becomes the first weigh-in (journal 0016 then
drops the old field). Going back puts the latest weigh-in into Settings again."""

from django.db import migrations


def forward(apps, schema_editor):
    Profile = apps.get_model("journal", "Profile")
    WeighIn = apps.get_model("weight", "WeighIn")
    for profile in Profile.objects.filter(body_weight_kg__isnull=False):
        WeighIn.objects.create(
            user_id=profile.user_id,
            measured_at=profile.updated_at,
            weight_kg=profile.body_weight_kg,
            source="settings",
        )


def backward(apps, schema_editor):
    Profile = apps.get_model("journal", "Profile")
    WeighIn = apps.get_model("weight", "WeighIn")
    for profile in Profile.objects.all():
        latest = WeighIn.objects.filter(user_id=profile.user_id).order_by("-measured_at").first()
        if latest:
            Profile.objects.filter(pk=profile.pk).update(body_weight_kg=latest.weight_kg)
    WeighIn.objects.filter(source="settings").delete()


class Migration(migrations.Migration):
    dependencies = [
        ("weight", "0001_initial"),
        ("journal", "0015_profile_height_cm"),
    ]

    operations = [migrations.RunPython(forward, backward)]
