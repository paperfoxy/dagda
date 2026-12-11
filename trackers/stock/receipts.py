"""Pasted receipts (Phase 8.3).

Python reads the lines (name, quantity, weight, price, discounts) and logs every line it
has seen before from a saved ReceiptName. The lines it hasn't seen go to brigit as one
stock task; when brigit logs one with log_purchase (receipt_line), the name is saved, so
next time that line skips brigit. Nothing is read from pictures: receipt text only.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from django.db import transaction
from django.utils import timezone

from agent.registry import registry
from trackers.stock import services
from trackers.stock.models import Move, Receipt, ReceiptLine, ReceiptName, normalise

SHOPS = (
    "Tesco",
    "Sainsbury's",
    "Asda",
    "Morrisons",
    "Aldi",
    "Lidl",
    "Co-op",
    "Waitrose",
    "M&S",
    "Iceland",
    "Ocado",
    "Boots",
    "Superdrug",
    "Home Bargains",
    "B&M",
    "Farmfoods",
)

PRICE = re.compile(r"(-)?\s*£?\s*(\d{1,4}\.\d{2})(-)?\s*[A-Z*]{0,2}\s*$")
QTY = re.compile(r"^\s*(\d{1,3})\s*[xX@*]\s+")
WEIGHT = re.compile(r"(\d+(?:\.\d+)?)\s*kg\b", re.IGNORECASE)
# "0.840 kg @ £0.90/kg" or "0.840kg x £0.90 /kg"
WEIGHED = re.compile(r"(\d+(?:\.\d+)?)\s*kg\s*[@x]\s*£?\s*\d+(?:\.\d+)?\s*/\s*kg", re.IGNORECASE)
NOT_ITEMS = re.compile(
    r"\b(sub\s*-?total|total|balance|to pay|amount due|visa|mastercard|debit|credit card"
    r"|card payment|cash|change due|change|vat|you saved|total savings|points|thank"
    r"|items? sold|contactless|auth code|merchant|terminal|refund)\b",
    re.IGNORECASE,
)
DISCOUNT = re.compile(
    r"\b(clubcard price|nectar price|offer|discount|promo|saving|multibuy)\b", re.IGNORECASE
)
LETTERS = re.compile(r"[A-Za-z]{2}")


@dataclass
class Line:
    text: str
    quantity: float = 1
    weight_g: float | None = None
    price_pence: int | None = None


def shop_in(text: str) -> str:
    head = text[:300].lower()
    for shop in SHOPS:
        if shop.lower().replace("'", "") in head.replace("'", ""):
            return shop
    return ""


def _clean(name: str) -> str:
    return " ".join(name.strip(" .:-*").split())


def parse(text: str) -> list[Line]:
    """Item lines from receipt text, with discounts taken off the line above."""
    lines: list[Line] = []
    waiting: str | None = None  # a name whose price is on the next line
    for raw in text.splitlines():
        row = raw.strip()
        if not row:
            continue
        price = PRICE.search(row)
        if price is None:
            if NOT_ITEMS.search(row) or not LETTERS.search(WEIGHED.sub("", row)):
                waiting = None
            else:
                waiting = row
            continue
        name = row[: price.start()].strip()
        pence = round(float(price.group(2)) * 100)
        if price.group(1) or price.group(3) or name.endswith("-"):
            if lines and lines[-1].price_pence is not None:
                lines[-1].price_pence = max(0, lines[-1].price_pence - pence)
            waiting = None
            continue
        if DISCOUNT.search(name) and lines:
            if lines[-1].price_pence is not None:
                lines[-1].price_pence = max(0, lines[-1].price_pence - pence)
            waiting = None
            continue
        weighed = WEIGHED.search(name)
        bare = WEIGHED.sub("", name).strip()
        if not LETTERS.search(bare) and waiting:
            bare = waiting  # "BANANAS LOOSE" then "0.84 kg @ £0.90/kg  £0.76"
        waiting = None
        if NOT_ITEMS.search(bare) or not LETTERS.search(bare):
            continue
        quantity = 1.0
        q = QTY.match(bare)
        if q:
            quantity, bare = float(q.group(1)), bare[q.end() :]
        line = Line(_clean(bare), quantity, None, pence)
        if weighed:
            line.weight_g = round(float(weighed.group(1)) * 1000)
        if line.text:
            lines.append(line)
    return lines


def looks_like_receipt(text: str) -> bool:
    """Three or more lines ending in a price: read as a receipt, not a sentence."""
    if registry.get("stock") is None:
        return False
    priced = [r for r in text.splitlines() if PRICE.search(r.strip()) and LETTERS.search(r)]
    return len(priced) >= 3


def name_for(shop: str, key: str) -> ReceiptName | None:
    found = ReceiptName.objects.filter(key=key, shop=normalise(shop)).first() if shop else None
    return found or ReceiptName.objects.filter(key=key, shop="").first()


def _amount(saved: ReceiptName, line: ReceiptLine) -> float:
    item = saved.item
    if line.weight_g and item.unit == "g":
        return line.weight_g
    per = saved.amount or item.pack_size or 1
    return per * line.quantity


@transaction.atomic
def take(
    text: str,
    *,
    user=None,
    shop: str = "",
    at=None,
    source: str = "web",
    pairs: dict | None = None,
    skips: set | None = None,
):
    """Read a pasted receipt: an entry for it, known lines logged now, and one stock task
    for brigit with the rest. Returns the Receipt.

    From Finish shop, `pairs` maps a new line's place (0 = first item line) to the
    basket tick it is, so it's logged as that item and learned; `skips` are places
    marked "not stock"."""
    pairs, skips = pairs or {}, skips or set()
    from journal.models import Entry, Job

    at = at or timezone.now()
    shop = shop.strip() or shop_in(text)
    entry = Entry.objects.create(text=text, source=Entry.Source.RECEIPT, user=user)
    receipt = Receipt.objects.create(shop=shop, at=at, text=text, entry=entry)
    unknown = []
    for place, parsed in enumerate(parse(text)):
        line = ReceiptLine.objects.create(
            receipt=receipt,
            text=parsed.text[:120],
            key=normalise(parsed.text)[:120],
            quantity=parsed.quantity,
            weight_g=parsed.weight_g,
            price_pence=parsed.price_pence,
        )
        saved = name_for(shop, line.key)
        if saved is None and place in skips:
            skip(line)
        elif saved is None and place in pairs and pairs[place].item is not None:
            tick = pairs[place]
            if line.weight_g and tick.item.unit == "g":
                amount = line.weight_g
            else:
                amount = tick.amount or (tick.item.pack_size or 1) * line.quantity
            move = services.add_move(
                tick.item, Move.Kind.BOUGHT, amount, at, entry=entry, price_pence=line.price_pence
            )
            learn(line, move)
        elif saved is None:
            unknown.append(line)
        elif saved.skip or saved.item is None:
            line.status = ReceiptLine.Status.SKIPPED
            line.save(update_fields=["status"])
        else:
            line.move = services.add_move(
                saved.item,
                Move.Kind.BOUGHT,
                _amount(saved, line),
                at,
                entry=entry,
                product=saved.product,
                price_pence=line.price_pence,
            )
            line.status = ReceiptLine.Status.MATCHED
            line.save(update_fields=["status", "move"])
    if unknown:
        listed = "\n".join(f"[line {line.pk}] {line.label()}" for line in unknown)
        Job.objects.create(
            entry=entry,
            kind=Job.Kind.TASK,
            tracker="stock",
            mode=Job.Mode.CHANGE,
            instruction=(
                f"These lines from a {shop or 'shop'} receipt are new to Dagda. For each "
                "thing bought, call log_purchase with receipt_line set to its line number; "
                "call skip_receipt_lines for lines that are not stock (bag charges, "
                f"deposits, gift cards, services).\n{listed}"
            ),
            status=Job.Status.QUEUED,
        )
    return receipt


def learn(line: ReceiptLine, move: Move) -> None:
    """brigit logged a new line: link it, and save its name for next time."""
    line.move, line.status = move, ReceiptLine.Status.LOGGED
    line.save(update_fields=["move", "status"])
    if line.weight_g and move.item.unit == "g":
        per = None  # weighed: the receipt says how much each time
    else:
        per = move.amount / (line.quantity or 1)
    ReceiptName.objects.update_or_create(
        shop=normalise(line.receipt.shop),
        key=line.key,
        defaults={"item": move.item, "product": move.product, "amount": per, "skip": False},
    )


def skip(line: ReceiptLine) -> None:
    line.status = ReceiptLine.Status.SKIPPED
    line.save(update_fields=["status"])
    ReceiptName.objects.update_or_create(
        shop=normalise(line.receipt.shop),
        key=line.key,
        defaults={"item": None, "product": None, "amount": None, "skip": True},
    )
