"""The shopping list (Phase 8.5): what's needed minus what's in stock.

An item goes on the list when it's below its keep-at-least level now, or its forecast
says it runs out within the cover window (3 days unless you change it on the list), or
you added it. How much to buy brings it back up to its level and covers the window,
rounded up to whole packs (or things)."""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date, timedelta

from django.db import transaction
from django.utils import timezone

from trackers.stock import forecast, services
from trackers.stock.models import ListAdd, ShoppingPrefs, StockItem, Tick, Trip

COVER_DAYS = 3
SUGGEST_AFTER_DAYS = 21  # Ben, 9 Dec: Dagda suggests keep levels after three weeks


@dataclass
class Need:
    item: StockItem
    have: float
    buy: float  # in the item's unit, whole packs or things
    reason: str  # "below 2", "runs out Thu", "you added"
    urgent: bool = False  # out now, or runs out today/tomorrow
    section: str = ""

    @property
    def buy_text(self) -> str:
        return services.fmt_short(self.item, self.buy)

    @property
    def have_text(self) -> str:
        return services.fmt_short(self.item, self.have)


def _whole(item: StockItem, amount: float) -> float:
    size = item.pack_size or 1
    return max(1, math.ceil(round(amount / size, 3))) * size


def needs(today: date, cover_days: int = COVER_DAYS) -> list[Need]:
    """Everything to buy, sorted by shop section, then urgent first, then name."""
    items = list(StockItem.objects.select_related("section").exclude(pack_label="portion"))
    outlook = forecast.outlooks(today, items)
    found = []
    horizon = today + timedelta(days=cover_days)
    for item in items:
        o = outlook[item.pk]
        have = o.have
        short = item.keep_at_least is not None and have < item.keep_at_least
        running = o.runs_out is not None and o.runs_out <= horizon
        if not (short or running):
            continue
        want = 0.0
        if item.keep_at_least is not None:
            want = item.keep_at_least - have
        if o.per_day:
            want = max(want, o.per_day * cover_days + (item.keep_at_least or 0) - have)
        buy = _whole(item, want)
        if have <= 0:
            reason = "out"
        elif short:
            reason = f"below {services.fmt_short(item, item.keep_at_least)}"
        elif o.runs_out <= today:
            reason = "runs out today"
        else:
            reason = f"runs out {o.runs_out:%a}"
        found.append(
            Need(
                item=item,
                have=have,
                buy=buy,
                reason=reason,
                urgent=have <= 0
                or (o.runs_out is not None and o.runs_out <= today + timedelta(days=1)),
                section=item.section.name if item.section else "Other",
            )
        )
    found.sort(
        key=lambda n: (n.item.section.order if n.item.section else 99, not n.urgent, n.item.name)
    )
    return found


# -- The list as shown, with ticks and things added by hand ---------------------------


@dataclass
class Row:
    """One card on the list."""

    key: str  # "i<item pk>" for a stock item, "a<ListAdd pk>" for a by-hand name
    name: str
    section: str
    order: int
    item: StockItem | None = None
    add: ListAdd | None = None
    buy: float | None = None
    reason: str = ""
    urgent: bool = False
    tick: Tick | None = None

    @property
    def buy_text(self) -> str:
        if self.item is None or self.buy is None:
            return ""
        return services.fmt_short(self.item, self.buy)

    @property
    def keep_text(self) -> str:
        if self.item is None or self.item.keep_at_least is None:
            return "–"
        return services.fmt_short(self.item, self.item.keep_at_least)


def _section(item: StockItem | None) -> tuple[str, int]:
    if item is not None and item.section is not None:
        return item.section.name, item.section.order
    return "Other", 99


def one_pack(item: StockItem) -> float:
    return item.pack_size or 1


def rows(today: date, cover_days: int, trip: Trip | None) -> list[Row]:
    """Needs, things added, and anything already ticked, sorted by shop section."""
    found: dict[str, Row] = {}
    for need in needs(today, cover_days):
        name, order = _section(need.item)
        found[f"i{need.item.pk}"] = Row(
            f"i{need.item.pk}",
            need.item.name,
            name,
            order,
            item=need.item,
            buy=need.buy,
            reason=need.reason,
            urgent=need.urgent,
        )
    for add in ListAdd.objects.filter(done_at__isnull=True).select_related("item__section"):
        if add.item_id and f"i{add.item_id}" in found:
            row = found[f"i{add.item_id}"]
            row.add = add
            if add.amount:
                row.buy = add.amount
            continue
        key = f"i{add.item_id}" if add.item_id else f"a{add.pk}"
        name, order = _section(add.item)
        found[key] = Row(
            key,
            add.item.name if add.item else add.name,
            name,
            order,
            item=add.item,
            add=add,
            buy=add.amount or (one_pack(add.item) if add.item else None),
            reason="you added",
        )
    if trip is not None:
        for tick in trip.ticks.select_related("item__section", "add"):
            key = f"i{tick.item_id}" if tick.item_id else f"a{tick.add_id}"
            if key not in found:  # ticked, then the cover window changed
                name, order = _section(tick.item)
                found[key] = Row(
                    key, tick.name, name, order, item=tick.item, add=tick.add, buy=tick.amount
                )
            found[key].tick = tick
    return sorted(found.values(), key=lambda r: (r.order, r.section, not r.urgent, r.name))


def groups(found: list[Row]) -> list[dict]:
    out: list[dict] = []
    for row in found:
        if not out or out[-1]["name"] != row.section:
            out.append({"name": row.section, "rows": []})
        out[-1]["rows"].append(row)
    return out


def find_row(key: str, today: date) -> Row | None:
    prefs = ShoppingPrefs.get()
    return next((r for r in rows(today, prefs.cover_days, Trip.current()) if r.key == key), None)


@transaction.atomic
def toggle(row: Row) -> Tick | None:
    """Tick a card into the basket, or take it back out. Logs nothing."""
    if row.tick is not None:
        row.tick.delete()
        row.tick = None
        return None
    trip = Trip.current() or Trip.objects.create()
    row.tick = Tick.objects.create(
        trip=trip, item=row.item, add=row.add, name=row.name, amount=row.buy
    )
    return row.tick


def add(text: str, amount: float | None = None, *, entry=None, job=None) -> ListAdd:
    """Put something on the list: a known stock item when the name is one."""
    name = " ".join(text.split())[:80]
    item = services.find(name)
    existing = ListAdd.objects.filter(done_at__isnull=True)
    found = existing.filter(item=item).first() if item else existing.filter(name=name).first()
    if found:
        if amount:
            found.amount = amount
            found.save(update_fields=["amount"])
        return found
    return ListAdd.objects.create(
        item=item,
        name=item.name if item else name,
        amount=amount,
        source_entry=entry,
        source_job=job,
    )


def remove(add_row: ListAdd) -> None:
    add_row.done_at = timezone.now()
    add_row.save(update_fields=["done_at"])
    Tick.objects.filter(add=add_row, trip__finished_at__isnull=True).delete()


def step_level(item: StockItem, direction: int) -> None:
    """The −/+ keys on a card: keep-at-least up or down one pack (or one thing)."""
    step = one_pack(item)
    now = item.keep_at_least or 0
    new = max(0.0, now + step * direction)
    item.keep_at_least = new or None
    item.save(update_fields=["keep_at_least"])


def suggestions(today: date) -> list[dict]:
    """Items with three weeks of use whose suggested level differs from their own."""
    found = []
    for o in forecast.outlooks(today).values():
        if o.item.pack_label == "portion" or o.days_seen < SUGGEST_AFTER_DAYS:
            continue
        level = forecast.suggested_level(o)
        if level and level != o.item.keep_at_least:
            now = o.item.keep_at_least
            found.append(
                {
                    "item": o.item,
                    "level": level,
                    "text": services.fmt_short(o.item, level),
                    "now": services.fmt_short(o.item, now) if now else "none",
                }
            )
    return sorted(found, key=lambda s: s["item"].name)[:8]
