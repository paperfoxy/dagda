"""Forecasts in Python (Phase 8.4): how fast each item goes, when it runs out, and
what to use soon. No brigit call.

Each item's moves are walked oldest first. Purchases (and batches made) go in as lots
with a use-by date: a date typed on the purchase, else the day bought plus the item's
shelf life. Uses and throw-aways take the oldest lots first; a stock check that finds
less than expected counts the difference as used. The use rate is what went in the last
four weeks (at least one week of history), so the run-out date follows recent habits.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta

from dagda import days
from trackers.stock.models import ADDS, Move, StockItem

WINDOW_DAYS = 28
MIN_HISTORY_DAYS = 7
SOON_DAYS = 2  # use within this many days: "use soon"


@dataclass
class Outlook:
    item: StockItem
    have: float = 0.0
    per_day: float | None = None  # in the item's unit
    runs_out: date | None = None
    use_by: date | None = None  # the oldest lot still in stock
    lots: list = field(default_factory=list)  # [amount, use_by or None], oldest first
    days_seen: int = 0  # days since its first move

    @property
    def per_week(self) -> float | None:
        return None if self.per_day is None else self.per_day * 7

    def gone_off(self, today: date) -> bool:
        return self.use_by is not None and self.use_by < today and self.have > 0

    def use_soon(self, today: date) -> bool:
        return (
            self.use_by is not None
            and today <= self.use_by <= today + timedelta(days=SOON_DAYS)
            and self.have > 0
        )


def _take(lots: list, amount: float) -> None:
    while amount > 1e-9 and lots:
        lot = lots[0]
        used = min(lot[0], amount)
        lot[0] -= used
        amount -= used
        if lot[0] <= 1e-9:
            lots.pop(0)


def outlooks(today: date, items=None) -> dict[int, Outlook]:
    """Every item's outlook (or just these items'), by item id."""
    items = list(StockItem.objects.all() if items is None else items)
    found = {i.pk: Outlook(i) for i in items}
    window_start = days.day_start(today - timedelta(days=WINDOW_DAYS - 1))
    used: dict[int, float] = {}
    first: dict[int, object] = {}
    moves = (
        Move.objects.filter(item__in=items)
        .order_by("at", "id")
        .values_list("item_id", "kind", "amount", "at", "use_by")
    )
    for item_id, kind, amount, at, use_by in moves:
        o = found[item_id]
        first.setdefault(item_id, at)
        gone = 0.0
        if kind in ADDS:
            shelf = o.item.shelf_days
            expiry = use_by or (days.day_of(at) + timedelta(days=shelf) if shelf else None)
            o.lots.append([amount, expiry])
            o.have += amount
        elif kind == Move.Kind.CHECKED:
            if amount < o.have:
                gone = o.have - amount
                _take(o.lots, gone)
            elif amount > o.have:
                o.lots.append([amount - o.have, None])  # found more: age unknown
            o.have = amount
        else:
            gone = min(amount, o.have)
            _take(o.lots, gone)
            o.have = max(0.0, o.have - amount)
        if gone and at >= window_start:
            used[item_id] = used.get(item_id, 0.0) + gone
    end = days.day_start(today + timedelta(days=1))
    for item_id, o in found.items():
        o.have = round(o.have, 3)
        if item_id in first:
            o.days_seen = int((end - first[item_id]).total_seconds() // 86400)
            span = (end - max(first[item_id], window_start)).total_seconds() / 86400
            if span >= MIN_HISTORY_DAYS and used.get(item_id):
                o.per_day = used[item_id] / span
        if o.per_day and o.have > 0:
            o.runs_out = today + timedelta(days=int(o.have / o.per_day))
        elif o.per_day and o.have <= 0:
            o.runs_out = today
        dated = [lot[1] for lot in o.lots if lot[1] is not None and lot[0] > 1e-9]
        o.use_by = min(dated) if dated else None
    return found


def suggested_level(o: Outlook, cover_days: int = 4) -> float | None:
    """A keep-at-least level to suggest after three weeks of use (Ben, 9 Dec, Q5): enough
    for a few days, rounded up to whole packs or things."""
    import math

    if o.per_day is None:
        return None
    need = o.per_day * cover_days
    size = o.item.pack_size or 1
    return max(1, math.ceil(need / size)) * size
