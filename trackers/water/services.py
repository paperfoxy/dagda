"""Plain functions for reading and writing drinks. Tools, the button and pages use these."""

from __future__ import annotations

from datetime import date, timedelta

from django.db.models import Sum
from django.utils import timezone

from dagda.days import bounds, day_of, day_start
from trackers.water.models import Container, Drink, normalise

PINT_ML = 568
UNITS = {"ml": 1, "l": 1000, "litre": 1000, "liter": 1000, "pint": PINT_ML}


# Words for a saved container (review 4: "a cup of tea" asked how much every time).
ALIASES = {"cup": "mug", "cups": "mug", "cuppa": "mug"}


def find_container(name: str) -> Container | None:
    """A saved container by name, forgiving plurals: "glasses", "big mugs"."""
    key = normalise(name)
    for lead in ("my ", "the ", "a ", "water "):  # "my water bottle" is the bottle
        if key.startswith(lead) and len(key) > len(lead):
            key = key[len(lead) :]
    key = ALIASES.get(key, key)
    for candidate in (key, key.removesuffix("es"), key.removesuffix("s")):
        found = Container.objects.filter(name=candidate).first()
        if found:
            return found
    return None


def describe(d: Drink) -> str:
    """One line: "Water 500 ml (2 x glass), Sat 05 Dec 14:10"."""
    when = timezone.localtime(d.drunk_at)
    what = f"{d.get_kind_display()} {d.ml} ml"
    if d.container:
        what += f" ({d.count} x {d.container.name})" if d.count > 1 else f" ({d.container.name})"
    return f"{what}, {day_of(when):%a %d %b} {when:%H:%M}"


def day_total(day: date) -> int:
    start, end = bounds(day)
    total = Drink.objects.filter(drunk_at__gte=start, drunk_at__lt=end).aggregate(n=Sum("ml"))
    return total["n"] or 0


def recent(today: date, days: int = 2) -> list[Drink]:
    since = day_start(today - timedelta(days=days - 1))
    return list(Drink.objects.filter(drunk_at__gte=since).select_related("container")[:60])


def containers_line() -> str:
    parts = [
        f"{c.name} {c.ml} ml" if c.ml else f"{c.name} (not measured)"
        for c in Container.objects.all()
    ]
    return "; ".join(parts)


def undo_entry(entry) -> int:
    removed, _ = Drink.objects.filter(source_entry=entry).delete()
    return removed


def undo_job(job) -> int:
    removed, _ = Drink.objects.filter(source_job=job).delete()
    return removed


def claim_records(entry, job) -> None:
    Drink.objects.filter(source_entry=entry, source_job__isnull=True).update(source_job=job)


# -- Health Connect ---------------------------------------------------------------------


def save_health(records: list[dict], user) -> int:
    """HC Webhook `hydration`: {liters, start_time, end_time, metadata}, as water."""
    from agent import health
    from trackers.water.models import Drink

    saved = 0
    for r in records:
        try:
            at, litres = health.when(r, "start_time"), health.number(r, "liters")
        except health.BadRecord:
            continue
        ml = round(litres * 1000)
        if not 0 < ml <= 5000:
            continue
        Drink.objects.update_or_create(
            external_key=health.key(r, f"hc:hydration:{at.isoformat()}"),
            defaults={"drunk_at": at, "ml": ml, "source": Drink.Source.DEVICE, "user": user},
        )
        saved += 1
    return saved


def forget_health(ids: list[str]) -> int:
    from agent import health
    from trackers.water.models import Drink

    removed, _ = Drink.objects.filter(external_key__in=health.keys(ids)).delete()
    return removed
