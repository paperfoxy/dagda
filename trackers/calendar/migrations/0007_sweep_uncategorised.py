import django.db.models.deletion
from django.db import migrations, models


def link_jobs(apps, schema_editor):
    """Events already sent to brigit get their task linked, so they aren't sent twice."""
    Event = apps.get_model("calendar", "Event")
    Job = apps.get_model("journal", "Job")
    for e in Event.objects.filter(category__isnull=True, category_queued_at__isnull=False):
        job = (
            Job.objects.filter(tracker="calendar", instruction__contains=f"[id {e.pk}]")
            .order_by("-pk")
            .first()
        )
        if job is not None:
            Event.objects.filter(pk=e.pk).update(category_job=job, category_tries=1)


class Migration(migrations.Migration):
    dependencies = [
        ("calendar", "0006_custom_categories"),
        ("journal", "0023_calendar_source"),
    ]

    operations = [
        migrations.RemoveField(model_name="event", name="needs_category"),
        migrations.AddField(
            model_name="event",
            name="category_left",
            field=models.BooleanField(default=False),
        ),
        migrations.AddField(
            model_name="event",
            name="category_job",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="+",
                to="journal.job",
            ),
        ),
        migrations.AddField(
            model_name="event",
            name="category_tries",
            field=models.PositiveSmallIntegerField(default=0),
        ),
        migrations.RunPython(link_jobs, migrations.RunPython.noop),
    ]
