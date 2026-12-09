"""The shopping list (Phase 8.5): what's needed minus what's in stock.

An item goes on the list when it's below its keep-at-least level now, or its forecast
says it runs out within the cover window (3 days unless you change it on the list), or
you added it. How much to buy brings it back up to its level and covers the window,
rounded up to whole packs (or things)."""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date, timedelta

from trackers.stock import forecast, services
from trackers.stock.models import StockItem

COVER_DAYS = 3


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
