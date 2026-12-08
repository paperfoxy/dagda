"""Custom categories (Ben, 8 Dec): no built-in ones. brigit always asks at first, offering
the most used; a name typed that Dagda hasn't seen makes a new category, coloured as far
from the existing ones as it can be (the gaps narrow as there are more)."""

from __future__ import annotations

import random
import re

from django.db.models import Count, F, Q

from trackers.calendar.models import Category


def _gap(a: int, b: int) -> int:
    d = abs(a - b) % 360
    return min(d, 360 - d)


def pick_hue(taken: list[int], rng: random.Random | None = None) -> int:
    """A hue far from every one taken: among the hues whose nearest neighbour is at least
    80% as far as the best possible, pick one at random."""
    rng = rng or random.Random()
    if not taken:
        return rng.randrange(360)
    room = {h: min(_gap(h, t) for t in taken) for h in range(360)}
    best = max(room.values())
    return rng.choice([h for h, r in room.items() if r >= best * 0.8])


def find(name: str) -> Category | None:
    name = " ".join(name.split())
    return Category.objects.filter(name__iexact=name).first() if name else None


def get_or_make(name: str) -> tuple[Category, bool]:
    """The category with this name (any case), or a new one with its own colour."""
    name = " ".join(name.split())[:40]
    found = find(name)
    if found:
        return found, False
    taken = list(Category.objects.values_list("hue", flat=True))
    made = Category.objects.create(
        name=name[:1].upper() + name[1:],
        hue=pick_hue(taken),
        is_gym=name.casefold() == "gym",
    )
    return made, True


def with_uses(qs=None):
    """Categories with how many live events are in each (as main or also)."""
    qs = Category.objects.all() if qs is None else qs
    return qs.annotate(
        main=Count("events", filter=Q(events__cancelled_at__isnull=True), distinct=True),
        extra=Count("also_events", filter=Q(also_events__cancelled_at__isnull=True), distinct=True),
    ).annotate(uses=F("main") + F("extra"))


def top(n: int = 3) -> list[Category]:
    """The most used categories, for brigit's question buttons. One made with the +
    key and never used isn't offered (review 5)."""
    return list(with_uses().filter(uses__gt=0).order_by("-uses", "name")[:n])


def split(text: str) -> list[str]:
    """Several categories in one answer: "Work, Gigs" or "Work & Gigs" (Ben, 8 Dec)."""
    parts = re.split(r"\s*(?:,|&|\+|/|;)\s*", text or "")
    out: list[str] = []
    for p in parts:
        p = " ".join(p.split())
        if p and p.casefold() not in {o.casefold() for o in out}:
            out.append(p)
    return out


def set_on(event, cats: list[Category]) -> None:
    """File a saved event under these categories, the first as the main one."""
    event.category = cats[0] if cats else None
    event.save(update_fields=["category"])
    event.also.set(cats[1:])


def _resend(events) -> None:
    """Events whose categories changed here: send them to the phone again."""
    from trackers.calendar import sync
    from trackers.calendar.models import Event

    Event.objects.filter(pk__in=[e.pk for e in events], calendar__is_default=True).update(
        dirty=True
    )
    sync.flush_quietly()


def merge(cat: Category, into: Category) -> int:
    """Fold one category into another (Q3, review 5): its events move to `into`, then it
    goes. Returns how many events moved."""
    from trackers.calendar.models import Event

    if cat.pk == into.pk:
        return 0
    events = list(Event.objects.filter(Q(category=cat) | Q(also=cat)).distinct())
    for e in events:
        if e.category_id == cat.pk:
            e.category = into
            e.save(update_fields=["category"])
            e.also.remove(into)
        else:
            e.also.remove(cat)
            if e.category_id != into.pk:
                e.also.add(into)
    cat.delete()
    _resend(events)
    return len(events)


def delete(cat: Category) -> int:
    """Remove a category (Q3, review 5). An event keeps any other categories it has (the
    next becomes its main one); one left with none is Uncategorised and isn't asked about
    again. Returns how many events it was on."""
    from trackers.calendar.models import Event

    events = list(Event.objects.filter(Q(category=cat) | Q(also=cat)).distinct())
    for e in events:
        if e.category_id == cat.pk:
            rest = [c for c in e.also.order_by("name") if c.pk != cat.pk]
            e.category = rest[0] if rest else None
            e.category_left = not rest
            e.save(update_fields=["category", "category_left"])
            if rest:
                e.also.remove(rest[0])
    cat.delete()
    _resend(events)
    return len(events)
