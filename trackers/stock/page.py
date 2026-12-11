"""What the Stock page and the dashboard Stock card show (Phase 8.6), worked out in
Python: each item's level against its keep line, run-out and use-by, last price and its
trend, plus what's on the shopping list."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta

from trackers.stock import forecast, services, shopping
from trackers.stock.models import Move, ShoppingPrefs, StockItem, Trip


@dataclass
class ItemRow:
    item: StockItem
    have: float
    outlook: forecast.Outlook
    prices: list[float] = field(default_factory=list)
    soon: bool = False  # use by within two days, or past it

    @property
    def left(self) -> str:
        return services.fmt_short(self.item, self.have)

    @property
    def keep(self) -> str:
        k = self.item.keep_at_least
        return services.fmt_short(self.item, k) if k else ""

    @property
    def out(self) -> bool:
        return self.have <= 0

    @property
    def low(self) -> bool:
        k = self.item.keep_at_least
        return k is not None and self.have < k

    @property
    def scale(self) -> float:
        """The gauge's full height: twice the keep line, or what's there, or a pack."""
        k = self.item.keep_at_least or 0
        return max(k * 2, self.have, self.item.pack_size or 1, 1)

    @property
    def fill(self) -> int:
        return round(min(1, self.have / self.scale) * 100)

    @property
    def keep_at(self) -> int | None:
        k = self.item.keep_at_least
        return round(k / self.scale * 100) if k else None

    @property
    def price(self) -> str:
        return f"£{self.prices[-1]:.2f}" if self.prices else ""

    @property
    def trend(self) -> int:
        """-1 cheaper, 0 same, 1 dearer than the time before."""
        if len(self.prices) < 2 or self.prices[-1] == self.prices[-2]:
            return 0
        return 1 if self.prices[-1] > self.prices[-2] else -1

    @property
    def spark(self) -> str:
        """SVG polyline points for the price trend, 60x16."""
        p = self.prices[-8:]
        if len(p) < 2:
            return ""
        lo, hi = min(p), max(p)
        span = (hi - lo) or 1
        step = 60 / (len(p) - 1)
        return " ".join(f"{i * step:.1f},{14 - (v - lo) / span * 12:.1f}" for i, v in enumerate(p))


def rows(today: date) -> list[ItemRow]:
    items = list(
        StockItem.objects.select_related("section")
        .exclude(pack_label="portion")
        .order_by("section__order", "name")
    )
    outlooks = forecast.outlooks(today, items)
    found = []
    for item in items:
        prices = [p for _, p in services.price_history(item, limit=8)]
        o = outlooks[item.pk]
        found.append(ItemRow(item, o.have, o, prices, o.use_soon(today) or o.gone_off(today)))
    return found


def groups(found: list[ItemRow]) -> list[dict]:
    out: list[dict] = []
    for row in found:
        name = row.item.section.name if row.item.section else "Other"
        if not out or out[-1]["name"] != name:
            out.append({"name": name, "rows": []})
        out[-1]["rows"].append(row)
    return out


def summary(today: date, found: list[ItemRow] | None = None) -> dict:
    """The few things worth seeing at a glance: out, low, use soon, the shopping list."""
    found = rows(today) if found is None else found
    prefs = ShoppingPrefs.get()
    listed = shopping.rows(today, prefs.cover_days, Trip.current())
    soon = sorted((r for r in found if r.soon), key=lambda r: r.outlook.use_by)
    return {
        "out": [r for r in found if r.out and r.item.keep_at_least],
        "low": [r for r in found if r.low and not r.out],
        "soon": soon,
        "to_get": len(listed),
        "basket": sum(1 for r in listed if r.tick),
        "listed": listed,
        "gauges": [r for r in found if r.item.keep_at_least][:7],
        "spent": _spent(today, 28),
        "next": _next(found),
        "count": _countdown(today, found),
        "week": _week(today, found),
    }


def _next(found: list[ItemRow]) -> list[ItemRow]:
    """What runs out first: out items with a keep level, then by run-out date."""
    far = date.max

    def key(r: ItemRow):
        if r.out:
            return (0, date.min)
        return (1, r.outlook.runs_out or far)

    pick = [r for r in found if (r.out and r.item.keep_at_least) or r.outlook.runs_out or r.low]
    return sorted(pick, key=key)[:5]


def _week(today: date, found: list[ItemRow]) -> list[dict]:
    """The next seven days, each with what runs out or is due to be used that day."""
    from datetime import timedelta

    out = []
    for n in range(7):
        day = today + timedelta(days=n)
        runs = [r.item.name for r in found if not r.out and r.outlook.runs_out == day]
        use = [r.item.name for r in found if r.outlook.use_by == day and r.have > 0]
        out.append({"day": day, "runs": runs, "use": use, "today": n == 0})
    return out


def _spent(today: date, n: int) -> float:
    from datetime import timedelta

    from dagda import days

    start = days.day_start(today - timedelta(days=n - 1))
    pence = sum(
        Move.objects.filter(
            kind=Move.Kind.BOUGHT, at__gte=start, price_pence__isnull=False
        ).values_list("price_pence", flat=True)
    )
    return pence / 100


def _countdown(today: date, found: list[ItemRow]) -> list[dict]:
    """Runs-out and use-by dates as days from today, soonest first (8.6 card)."""
    out = []
    for r in found:
        if r.out and r.item.keep_at_least:
            out.append({"name": r.item.name, "days": 0, "kind": "out"})
        elif r.outlook.runs_out and r.have > 0:
            out.append(
                {"name": r.item.name, "days": (r.outlook.runs_out - today).days, "kind": "runs"}
            )
        if r.outlook.use_by and r.have > 0 and r.outlook.use_by <= today + timedelta(days=7):
            out.append(
                {"name": r.item.name, "days": (r.outlook.use_by - today).days, "kind": "use"}
            )
    return sorted(out, key=lambda c: (c["days"], c["kind"] != "use"))
