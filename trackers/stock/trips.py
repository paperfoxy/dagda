"""Finish shop (Phase 8.5, Ben 9 Dec): the basket and the receipt logged together.

Ticks on the list only fill the basket. Finish shop reads the receipt (if there is one)
and lines each receipt line up with the basket: a line Dagda knows (a saved receipt
name) that is also ticked is one purchase, at the receipt's price and pack. A new line
can be paired with a ticked thing on the Finish page, which logs it and teaches Dagda
the name; unpaired new lines go to brigit as usual. Ticked things left over are logged
as ticked. So each thing counts once.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from django.db import transaction
from django.utils import timezone

from trackers.stock import receipts, services
from trackers.stock.models import ListAdd, Move, ReceiptLine, StockItem, Tick, Trip, normalise
from trackers.stock.shopping import one_pack

WORD = re.compile(r"[a-z]{3,}")


@dataclass
class PlanLine:
    place: int  # the item line's place on the receipt, from 0
    text: str
    price_pence: int | None
    item: StockItem | None = None  # known from a saved receipt name
    tick: Tick | None = None  # the basket tick it is (known, or the best guess)
    skip: bool = False  # saved as not stock

    @property
    def known(self) -> bool:
        return self.item is not None or self.skip

    @property
    def price_text(self) -> str:
        return "" if self.price_pence is None else f"{self.price_pence / 100:.2f}"

    @property
    def how(self) -> str:
        if self.skip:
            return "not stock"
        if self.item is not None:
            return "ticked + receipt" if self.tick else "on the receipt only"
        return "new line"


@dataclass
class Plan:
    shop: str = ""
    lines: list[PlanLine] = field(default_factory=list)
    left: list[Tick] = field(default_factory=list)  # ticked, not on the receipt
    loose: list[Tick] = field(default_factory=list)  # ticked names that aren't stock

    @property
    def new_lines(self) -> list[PlanLine]:
        return [line for line in self.lines if not line.known]


def _words(text: str) -> set[str]:
    return set(WORD.findall(text.lower()))


def _guess(text: str, ticks: list[Tick]) -> Tick | None:
    """The tick whose name shares most words with a new receipt line, if any."""
    words = _words(text)
    best, score = None, 0
    for tick in ticks:
        name = _words(tick.name)
        shared = len(name & words) + sum(1 for n in name for w in words if w.startswith(n[:4]))
        if shared > score:
            best, score = tick, shared
    return best


def plan(trip: Trip, text: str = "") -> Plan:
    ticks = list(trip.ticks.select_related("item"))
    stocked = [t for t in ticks if t.item_id]
    out = Plan(shop=receipts.shop_in(text) if text else "")
    out.loose = [t for t in ticks if not t.item_id]
    free = list(stocked)
    for place, parsed in enumerate(receipts.parse(text) if text else []):
        line = PlanLine(place, parsed.text, parsed.price_pence)
        saved = receipts.name_for(out.shop, normalise(parsed.text)[:120])
        if saved is not None and (saved.skip or saved.item is None):
            line.skip = True
        elif saved is not None:
            line.item = saved.item
            line.tick = next((t for t in free if t.item_id == saved.item_id), None)
            if line.tick:
                free.remove(line.tick)
        out.lines.append(line)
    for line in out.new_lines:  # best guesses, from what's still unpaired
        line.tick = _guess(line.text, free)
        if line.tick:
            free.remove(line.tick)
    out.left = free
    return out


def pairs_from(trip: Trip, text: str, form) -> tuple[dict[int, Tick], set[int]]:
    """The Finish page's choice for each new line: a tick's id, "skip", or "brigit"."""
    ticks = {t.pk: t for t in trip.ticks.select_related("item") if t.item_id}
    pairs, skips = {}, set()
    for line in plan(trip, text).new_lines:
        choice = form.get(f"line_{line.place}", "brigit")
        if choice == "skip":
            skips.add(line.place)
        elif choice.isdigit() and int(choice) in ticks:
            pairs[line.place] = ticks[int(choice)]
    return pairs, skips


@transaction.atomic
def finish(trip: Trip, text: str = "", *, form=None, user=None) -> Trip:
    """Log the shop: the receipt's lines, then ticked things the receipt didn't cover."""
    from journal.models import Entry

    now = timezone.now()
    text = text.strip()
    ticks = list(trip.ticks.select_related("item", "add"))
    if text:
        pairs, skips = pairs_from(trip, text, form or {})
        receipt = receipts.take(text, user=user, at=now, pairs=pairs, skips=skips)
        entry = receipt.entry
        trip.receipt = receipt
        bought: dict[int, list[Move]] = {}
        for line in ReceiptLine.objects.filter(receipt=receipt, move__isnull=False).select_related(
            "move"
        ):
            bought.setdefault(line.move.item_id, []).append(line.move)
    else:
        names = ", ".join(t.name for t in ticks) or "nothing"
        entry = Entry.objects.create(text=f"Shop: {names}", source=Entry.Source.SHOP, user=user)
        bought = {}
    for tick in ticks:
        if tick.item is None:
            continue
        on_receipt = bought.get(tick.item_id)
        if on_receipt:
            tick.move = on_receipt.pop(0)
        else:
            tick.move = services.add_move(
                tick.item, Move.Kind.BOUGHT, tick.amount or one_pack(tick.item), now, entry=entry
            )
        tick.save(update_fields=["move"])
    done = {t.add_id for t in ticks if t.add_id}
    got = set(
        Move.objects.filter(source_entry=entry, kind=Move.Kind.BOUGHT).values_list(
            "item_id", flat=True
        )
    )
    ListAdd.objects.filter(done_at__isnull=True).filter(pk__in=done).update(done_at=now)
    ListAdd.objects.filter(done_at__isnull=True, item_id__in=got).update(done_at=now)
    trip.entry = entry
    trip.finished_at = now
    trip.save(update_fields=["entry", "finished_at", "receipt"])
    return trip
