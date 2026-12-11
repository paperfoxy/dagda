"""Plain functions for stock: levels, amounts, finding items, writing moves. Tools,
pages and (later) receipts and the shopping list use these."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from django.db import transaction
from django.utils import timezone

from dagda.days import day_of
from trackers.stock.models import ADDS, Move, Product, Section, StockItem, normalise, singular

# Typed units, as the item's unit and a factor.
UNITS: dict[str, tuple[str, float]] = {
    "g": ("g", 1),
    "gram": ("g", 1),
    "kg": ("g", 1000),
    "kilo": ("g", 1000),
    "ml": ("ml", 1),
    "l": ("ml", 1000),
    "litre": ("ml", 1000),
    "liter": ("ml", 1000),
    "pint": ("ml", 568),
    "item": ("count", 1),
    "each": ("count", 1),
    "count": ("count", 1),
}
PACK_WORDS = {"pack", "packet", "bag", "bottle", "tin", "can", "jar", "box", "tub", "carton"}

# Rough stock words, as a share of one pack.
ROUGH = {"full": 1.0, "half": 0.5, "quarter": 0.25, "low": 0.15, "empty": 0.0}


class StockError(ValueError):
    """A problem brigit can fix (unknown item, unit that doesn't fit). The message is
    what it reads."""


def unit_key(unit: str | None) -> str:
    u = (unit or "").lower().strip().rstrip(".")
    if u.endswith("s") and u[:-1] in UNITS | dict.fromkeys(PACK_WORDS):
        u = u[:-1]
    return u


def find(name: str) -> StockItem | None:
    """An item by name, forgiving plurals and a leading "my"/"the"/"a"."""
    key = normalise(name)
    for lead in ("my ", "the ", "a ", "an ", "some "):
        if key.startswith(lead) and len(key) > len(lead):
            key = key[len(lead) :]
    for candidate in dict.fromkeys((key, singular(key))):
        found = StockItem.objects.filter(key=candidate).first()
        if found:
            return found
    # The other way round: "egg" typed, "eggs" saved.
    for item in StockItem.objects.filter(key__startswith=key[:3]):
        if singular(item.key) == singular(key):
            return item
    return None


def section_named(name: str | None) -> Section | None:
    if not name:
        return None
    key = normalise(name).replace("&", "and")
    for section in Section.objects.all():
        if normalise(section.name) == key:
            return section
    return None


def sections_line() -> str:
    return ", ".join(s.name for s in Section.objects.all())


def to_units(item: StockItem, amount: float, unit: str | None) -> float:
    """An amount typed in some unit, in the item's own unit. "2 packs" uses its pack
    size; a bare number counts packs for g/ml items and things for count items."""
    u = unit_key(unit)
    if u in UNITS:
        kind, factor = UNITS[u]
        if kind != item.unit:
            raise StockError(
                f"{item.name} is kept in {item.get_unit_display()}, not {unit}. "
                f"Give the amount in {item.unit}, or in packs."
            )
        return amount * factor
    if u in PACK_WORDS or u == "" or u == normalise(item.pack_label):
        if item.unit == StockItem.Unit.COUNT and u == "" and not item.pack_size:
            return amount
        if not item.pack_size:
            raise StockError(
                f"{item.name} has no pack size yet. Call ask_user how much one pack holds, "
                "or give the amount in g, ml or a count."
            )
        return amount * item.pack_size
    raise StockError(f"Unit {unit!r} is not known. Use g, kg, ml, l, pint, item or pack.")


def levels(items=None, *, before=None, moves=None) -> dict[int, float]:
    """What's in stock now (or up to `before`, inclusive), by item id: the last check plus
    what came and went since. `moves` narrows the moves counted (a queryset)."""
    moves = Move.objects.all() if moves is None else moves
    moves = moves.order_by("at", "id").values_list("item_id", "kind", "amount")
    if items is not None:
        moves = moves.filter(item__in=items)
    if before is not None:
        moves = moves.filter(at__lte=before)
    have: dict[int, float] = {}
    for item_id, kind, amount in moves:
        if kind == Move.Kind.CHECKED:
            have[item_id] = amount
        elif kind in ADDS:
            have[item_id] = have.get(item_id, 0) + amount
        else:
            have[item_id] = max(0.0, have.get(item_id, 0) - amount)
    # Sums of fractions leave crumbs (5.6e-17): keep three decimals.
    return {k: round(v, 3) for k, v in have.items()}


def level(item: StockItem) -> float:
    return levels([item]).get(item.pk, 0.0)


def _num(value: float, places: int) -> str:
    return f"{round(value, places):g}"


def fmt_amount(item: StockItem, amount: float) -> str:
    """ "750 g", "2.5 l", "3", or "1.5 bottles (3 l)" when it has a pack size."""
    amount = max(0.0, amount)
    if item.unit == StockItem.Unit.COUNT:
        text = _num(amount, 1)
    elif item.unit == StockItem.Unit.GRAMS:
        text = f"{_num(amount / 1000, 2)} kg" if amount >= 1000 else f"{amount:.0f} g"
    else:
        text = f"{_num(amount / 1000, 2)} l" if amount >= 1000 else f"{amount:.0f} ml"
    if item.pack_size and item.unit != StockItem.Unit.COUNT:
        packs = round(amount / item.pack_size, 1)
        if packs == 0 and amount > 0:
            return text  # less than a tenth of a pack: just the amount
        label = item.pack_label or "pack"
        return f"{packs:g} {label}{'' if packs == 1 else 's'} ({text})"
    return text


def fmt_short(item: StockItem, amount: float) -> str:
    """Packs alone when it has a pack size ("1.5 bottles"), for narrow tables."""
    text = fmt_amount(item, amount)
    return text.split(" (")[0]


def describe_item(item: StockItem, have: float | None = None) -> str:
    have = level(item) if have is None else have
    parts = [f"[id {item.pk}] {item.name}: {fmt_amount(item, have)}"]
    if item.keep_at_least:
        parts.append(f"keep at least {fmt_amount(item, item.keep_at_least)}")
    if item.section:
        parts.append(item.section.name)
    prices = price_history(item, limit=1)
    if prices:
        each = item.pack_label or ("pack" if item.pack_size else "each")
        parts.append(f"last paid £{prices[-1][1]:.2f} per {each}")
    return ", ".join(parts)


def describe_move(move: Move) -> str:
    when = timezone.localtime(move.at)
    verb = {
        "bought": "Bought",
        "made": "Made",
        "used": "Used",
        "thrown": "Threw away",
        "checked": "Checked",
    }
    amount = fmt_amount(move.item, move.amount)
    text = f"{verb[move.kind]} {amount} {move.item.name}"
    if move.kind == Move.Kind.CHECKED:
        text = f"Checked {move.item.name}: {amount} left"
    if move.price_pence is not None:
        text += f" (£{move.price_pence / 100:.2f})"
    return f"{text}, {day_of(when):%a %d %b} {when:%H:%M}"


def link_food(item: StockItem) -> None:
    """Point a food item at the meals Food with the same name, when there is one."""
    from trackers.meals.models import Food

    if item.kind != StockItem.Kind.FOOD or item.food_id:
        return
    keys = dict.fromkeys((item.key, singular(item.key)))
    food = Food.objects.filter(key__in=keys, is_recipe=False).first()
    if food:
        item.food = food
        item.save(update_fields=["food"])


@dataclass
class NewItem:
    name: str
    kind: str = StockItem.Kind.FOOD
    section: str | None = None
    kept_in: str | None = None  # "g", "ml" or "count"
    unit: str | None = None  # the unit an amount was typed in, when kept_in is missing


def get_or_make(spec: NewItem) -> tuple[StockItem, bool]:
    item = find(spec.name)
    if item:
        return item, False
    section = section_named(spec.section)
    if section is None:
        raise StockError(
            f"{spec.name} is new: give its section, one of: {sections_line()}. "
            "Pick the best fit yourself; don't ask."
        )
    if spec.kept_in in StockItem.Unit.values:
        unit = spec.kept_in
    else:
        u = unit_key(spec.unit)
        unit = UNITS[u][0] if u in UNITS else StockItem.Unit.COUNT
    item = StockItem.objects.create(
        name=spec.name.strip(), kind=spec.kind, unit=unit, section=section
    )
    link_food(item)
    return item, True


def product_for(item: StockItem, brand: str | None, pack_size: float | None) -> Product | None:
    if not brand:
        return None
    product, _ = Product.objects.get_or_create(
        item=item, brand=brand.strip(), defaults={"pack_size": pack_size}
    )
    return product


@transaction.atomic
def add_move(
    item: StockItem,
    kind: str,
    amount: float,
    at: datetime,
    *,
    entry=None,
    product: Product | None = None,
    price_pence: int | None = None,
    use_by=None,
) -> Move:
    return Move.objects.create(
        item=item,
        product=product,
        kind=kind,
        amount=max(0.0, amount),
        price_pence=price_pence,
        use_by=use_by,
        at=at,
        user=entry.user if entry is not None else None,
        source_entry=entry if entry is not None and entry.pk else None,
    )


def price_history(item: StockItem, limit: int = 20) -> list[tuple[datetime, float]]:
    """What one pack (or one thing) cost each time it was bought with a price, oldest
    first, in pounds: the price trend."""
    size = item.pack_size or 1
    rows = (
        Move.objects.filter(item=item, kind=Move.Kind.BOUGHT, price_pence__isnull=False)
        .exclude(amount=0)
        .order_by("-at")[:limit]
    )
    return [(m.at, round(m.price_pence / 100 * size / m.amount, 2)) for m in reversed(rows)]


def recent_moves(limit: int = 40) -> list[Move]:
    return list(Move.objects.select_related("item")[:limit])


def running_low() -> list[tuple[StockItem, float]]:
    """Items under their keep-at-least level, emptiest first."""
    items = list(StockItem.objects.filter(keep_at_least__isnull=False).select_related("section"))
    have = levels(items)
    low = [(i, have.get(i.pk, 0.0)) for i in items if have.get(i.pk, 0.0) < i.keep_at_least]
    return sorted(low, key=lambda pair: pair[1] / pair[0].keep_at_least)


# -- Undo -----------------------------------------------------------------------------


def undo_entry(entry) -> int:
    from trackers.stock.models import Batch, ListAdd

    adds, _ = ListAdd.objects.filter(source_entry=entry).delete()
    batches, _ = Batch.objects.filter(source_entry=entry).delete()
    removed, _ = Move.objects.filter(source_entry=entry).delete()
    return removed + batches + adds


def undo_job(job) -> int:
    from trackers.stock.models import Batch, ListAdd

    adds, _ = ListAdd.objects.filter(source_job=job).delete()
    batches, _ = Batch.objects.filter(source_job=job).delete()
    removed, _ = Move.objects.filter(source_job=job).delete()
    return removed + batches + adds


def claim_records(entry, job) -> None:
    from trackers.stock.models import Batch, ListAdd

    ListAdd.objects.filter(source_entry=entry, source_job__isnull=True).update(source_job=job)
    Move.objects.filter(source_entry=entry, source_job__isnull=True).update(source_job=job)
    Batch.objects.filter(source_entry=entry, source_job__isnull=True).update(source_job=job)
