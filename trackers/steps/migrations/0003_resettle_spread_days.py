"""Re-file step buckets already saved: a calendar date whose buckets were spread evenly
(a once-a-day total, as HC Webhook sends it) goes back on its own date rather than five
hours of it landing on the day before (Ben, 6 Dec). Then each day's phone total is
summed again."""

from datetime import datetime, time, timedelta

from django.db import migrations
from django.db.models import Sum
from django.utils import timezone

LONG = timedelta(hours=20)


def resettle(apps, schema_editor):
    from dagda.days import day_of

    StepBucket = apps.get_model("steps", "StepBucket")
    StepDay = apps.get_model("steps", "StepDay")
    dates = {timezone.localtime(s).date() for s in StepBucket.objects.values_list("start", flat=True)}
    touched = set()
    for d in dates:
        first = timezone.make_aware(datetime.combine(d, time.min))
        rows = list(StepBucket.objects.filter(start__gte=first, start__lt=first + timedelta(days=1)))
        counts = [b.count for b in rows if b.end - b.start < LONG]
        even = len(counts) >= 8 and max(counts) - min(counts) <= 1
        for b in rows:
            if b.end - b.start >= LONG:
                day = timezone.localtime(b.start).date()
            else:
                day = d if even else day_of(b.start)
            touched.update({b.day, day})
            if b.day != day:
                b.day = day
                b.save(update_fields=["day"])
    for day in touched:
        total = StepBucket.objects.filter(day=day).aggregate(n=Sum("count"))["n"]
        if total is None:
            StepDay.objects.filter(day=day, source="device").delete()
        else:
            StepDay.objects.update_or_create(
                day=day, source="device", defaults={"count": total}
            )


class Migration(migrations.Migration):
    dependencies = [("steps", "0002_buckets")]

    operations = [migrations.RunPython(resettle, migrations.RunPython.noop)]
