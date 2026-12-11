"""The Stock tracker (Phase 8): what's in the house, food and household, from what you
buy, use, throw away and count. brigit's tools write moves; what's in stock is worked
out from them (services.levels)."""

from __future__ import annotations

import re
from datetime import date, time, timedelta
from typing import Literal

from django.urls import reverse
from pydantic import BaseModel, ConfigDict, Field, field_validator

from agent.amounts import gave_numbers
from agent.contract import (
    Attention,
    EntryRecord,
    Tool,
    ToolContext,
    ToolResult,
    Tracker,
    Widget,
)
from agent.dates import resolve_date, resolve_event_date
from agent.prompts import DATE_WORDS, TIME_WORDS
from dagda import days
from journal.revisions import keep
from trackers.stock import services
from trackers.stock.models import Move, StockItem
from trackers.stock.services import NewItem, StockError

KEPT_IN = (
    'How a NEW item is counted: "g" for things weighed (rice, flour, cheese), "ml" for '
    'liquids (milk, oil, washing-up liquid), "count" for things counted (eggs, tins, '
    "loaves, toilet rolls, batteries). Leave out for items already in stock."
)
UNIT = "The unit of amount: g, kg, ml, l, pint, item, or pack (also bag, bottle, tin, jar)"


def _check_time(value: str | None) -> str | None:
    if value is not None and not re.fullmatch(r"\d{1,2}:\d{2}", value):
        raise ValueError("time must look like 14:30")
    return value


class WhenArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    date: str = Field(default="today", description=DATE_WORDS)
    time: str | None = Field(
        default=None, description=f"{TIME_WORDS}. Leave out unless the person says when"
    )

    @field_validator("time")
    @classmethod
    def _time(cls, value: str | None) -> str | None:
        return _check_time(value)


class PurchaseLine(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(
        min_length=1,
        max_length=80,
        description='The thing, generic and singular, no brand: "semi-skimmed milk", "egg"',
    )
    amount: float | None = Field(
        default=None, gt=0, le=100000, description="Only an amount the person gave"
    )
    unit: str | None = Field(default=None, description=f"With amount. {UNIT}")
    pack_size: float | None = Field(
        default=None, gt=0, le=100000, description='Size of one pack, if they said ("2 l")'
    )
    pack_unit: str | None = Field(default=None, description="With pack_size: g, kg, ml, l, pint")
    pack_label: str | None = Field(
        default=None, max_length=40, description='What a pack is called: "bottle", "bag"'
    )
    brand: str | None = Field(default=None, max_length=60, description="Only if they named one")
    price: float | None = Field(
        default=None, ge=0, le=10000, description="What it cost in all, in pounds, if given"
    )
    kind: StockItem.Kind = Field(default=StockItem.Kind.FOOD, description="food or household")
    kept_in: Literal["g", "ml", "count"] | None = Field(default=None, description=KEPT_IN)
    section: str | None = Field(
        default=None, description="For a NEW item: its shop section, from the list"
    )
    receipt_line: int | None = Field(
        default=None, description="For a receipt: the line number it came from"
    )
    shelf_days: int | None = Field(
        default=None,
        ge=1,
        le=3650,
        description="For a NEW item: about how many days it keeps once bought (milk 7, "
        "bread 5, frozen 90, tins 700). Your estimate is fine",
    )
    use_by: str | None = Field(
        default=None, description='Only a use-by date the person gave ("use by Friday")'
    )


class LogPurchaseArgs(WhenArgs):
    items: list[PurchaseLine] = Field(min_length=1, max_length=60)


class UseLine(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=80, description="The stock item's name")
    amount: float | None = Field(
        default=None, gt=0, le=100000, description="Only an amount the person gave"
    )
    unit: str | None = Field(default=None, description=f"With amount. {UNIT}")
    all: bool = Field(
        default=False, description='All of it: "finished the rice", "binned the milk"'
    )
    thrown_away: bool = Field(
        default=False, description="Thrown away (gone off, spilt), not used up"
    )


class LogUseArgs(WhenArgs):
    items: list[UseLine] = Field(min_length=1, max_length=40)


class CountLine(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=80)
    amount: float | None = Field(default=None, ge=0, le=100000, description="How much is left")
    unit: str | None = Field(default=None, description=f"With amount. {UNIT}")
    rough: Literal["full", "half", "quarter", "low", "empty"] | None = Field(
        default=None,
        description='A rough level of one pack, when no number: "about half a bag" = half, '
        '"nearly out" = low, "none left" = empty',
    )
    kind: StockItem.Kind = Field(default=StockItem.Kind.FOOD)
    kept_in: Literal["g", "ml", "count"] | None = Field(default=None, description=KEPT_IN)
    section: str | None = Field(default=None, description="For a NEW item: its shop section")


class SetStockArgs(WhenArgs):
    items: list[CountLine] = Field(min_length=1, max_length=60)


class SetItemArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=80, description="The stock item's name")
    keep_at_least: float | None = Field(
        default=None, ge=0, le=100000, description='"Always keep 2 milk": 2'
    )
    keep_unit: str | None = Field(
        default=None, description=f"With keep_at_least. {UNIT}. Leave out for packs or things"
    )
    pack_size: float | None = Field(default=None, gt=0, le=100000)
    pack_unit: str | None = Field(default=None, description="With pack_size: g, kg, ml, l, pint")
    pack_label: str | None = Field(default=None, max_length=40)
    section: str | None = Field(default=None, description="Move it to this shop section")
    shelf_days: int | None = Field(
        default=None, ge=1, le=3650, description="About how many days it keeps once bought"
    )
    rename: str | None = Field(default=None, max_length=80)


class SkipLinesArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    lines: list[int] = Field(min_length=1, description="Receipt line numbers that aren't stock")


class ListLine(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(
        min_length=1,
        max_length=80,
        description='Generic and singular for stock things ("semi-skimmed milk"); anything '
        'else as said ("birthday card")',
    )
    amount: float | None = Field(
        default=None, gt=0, le=100000, description="Only when the person gave a number"
    )
    unit: str | None = Field(default=None, description=f"With amount. {UNIT}")


class AddToListArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[ListLine] = Field(min_length=1, max_length=30)


class FindStockArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    search: str | None = Field(
        default=None, max_length=80, description="Words in the item's name; leave out for all"
    )


class FindMovesArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    days: int = Field(default=3, ge=1, le=60, description="Look back this many days")


class MoveIdArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    move_id: int = Field(description="The id from find_moves")


def _when(ctx: ToolContext, args: WhenArgs):
    day: date = resolve_date(args.date, ctx.today)
    if args.time:
        hours, minutes = (int(p) for p in args.time.split(":"))
        if hours > 23 or minutes > 59:
            raise ValueError("time is not a real time of day.")
        return days.at_on(day, time(hours, minutes))
    if day == ctx.today:
        return ctx.entered_at.replace(second=0, microsecond=0)
    return days.at_on(day, time(12, 0))


def _guard(ctx: ToolContext, *numbers) -> str | None:
    if any(n is not None for n in numbers) and not gave_numbers(ctx):
        return (
            "The person gave no number, so that amount would be a guess. Leave amount out "
            "(one pack is assumed), or call ask_user."
        )
    return None


def _set_pack(item: StockItem, size: float | None, unit: str | None, label: str | None) -> None:
    changed = []
    if size is not None:
        item.pack_size = services.to_units(item, size, unit or item.unit)
        changed.append("pack_size")
    if label:
        item.pack_label = services.unit_key(label)
        changed.append("pack_label")
    if changed:
        item.save(update_fields=changed)


def _receipt_line(ctx: ToolContext, number: int | None):
    from trackers.stock.models import ReceiptLine

    if number is None:
        return None
    line = ReceiptLine.objects.select_related("receipt").filter(pk=number).first()
    if line is None or ctx.entry is None or line.receipt.entry_id != ctx.entry.pk:
        raise StockError(f"Line {number} is not on this receipt.")
    return line


def _log_purchase(ctx: ToolContext, args: LogPurchaseArgs) -> ToolResult:
    from trackers.stock import receipts

    for line in args.items:
        why = _guard(ctx, line.amount, line.pack_size, line.price)
        if why:
            return ToolResult(False, f"{line.name}: {why}")
    at = _when(ctx, args)
    done = []
    try:
        for line in args.items:
            printed = _receipt_line(ctx, line.receipt_line)
            if printed is not None:
                at = printed.receipt.at
            item, new = services.get_or_make(
                NewItem(line.name, line.kind, line.section, line.kept_in, line.unit)
            )
            if line.shelf_days and (new or not item.shelf_days):
                item.shelf_days = line.shelf_days
                item.save(update_fields=["shelf_days"])
            if new or (line.pack_size and not item.pack_size):
                _set_pack(item, line.pack_size, line.pack_unit, line.pack_label)
            elif line.pack_label and not item.pack_label:
                _set_pack(item, None, None, line.pack_label)
            if line.amount is not None:
                amount = services.to_units(item, line.amount, line.unit)
            elif printed is not None and printed.weight_g and item.unit == StockItem.Unit.GRAMS:
                amount = printed.weight_g
            else:
                packs = printed.quantity if printed is not None else 1
                amount = services.to_units(item, packs, "pack" if item.pack_size else "")
            product = services.product_for(item, line.brand, item.pack_size)
            if line.price is not None:
                price = round(line.price * 100)
            else:
                price = printed.price_pence if printed is not None else None
            use_by = resolve_event_date(line.use_by, ctx.today) if line.use_by else None
            move = services.add_move(
                item,
                Move.Kind.BOUGHT,
                amount,
                at,
                entry=ctx.entry,
                product=product,
                price_pence=price,
                use_by=use_by,
            )
            if printed is not None:
                receipts.learn(printed, move)
            done.append(
                f"{services.fmt_amount(item, amount)} {item.name}" + (" (new)" if new else "")
            )
    except StockError as exc:
        return ToolResult(False, str(exc) + (f" Saved so far: {', '.join(done)}." if done else ""))
    return ToolResult(True, "Bought " + "; ".join(done) + ".")


def _skip_lines(ctx: ToolContext, args: SkipLinesArgs) -> ToolResult:
    from trackers.stock import receipts

    try:
        lines = [_receipt_line(ctx, n) for n in args.lines]
    except StockError as exc:
        return ToolResult(False, str(exc))
    for line in lines:
        receipts.skip(line)
    return ToolResult(True, "Skipped: " + "; ".join(line.text for line in lines) + ".")


def _log_use(ctx: ToolContext, args: LogUseArgs) -> ToolResult:
    for line in args.items:
        why = _guard(ctx, line.amount)
        if why:
            return ToolResult(False, f"{line.name}: {why}")
    at = _when(ctx, args)
    done = []
    for line in args.items:
        item = services.find(line.name)
        if item is None:
            return ToolResult(
                False,
                f"No stock item called {line.name!r}. Call find_stock to see what's kept; "
                "if it was never stocked, there's nothing to take out.",
            )
        have = services.level(item)
        if line.all or line.amount is None:
            if not line.all and item.pack_size:
                amount = item.pack_size  # "used a tin of tomatoes": one pack
            elif not line.all and item.unit == StockItem.Unit.COUNT:
                amount = 1
            else:
                amount = have
        else:
            try:
                amount = services.to_units(item, line.amount, line.unit)
            except StockError as exc:
                return ToolResult(False, str(exc))
        kind = Move.Kind.THROWN if line.thrown_away else Move.Kind.USED
        services.add_move(item, kind, min(amount, have) if have else amount, at, entry=ctx.entry)
        verb = "Threw away" if line.thrown_away else "Used"
        left = services.level(item)
        done.append(
            f"{verb} {services.fmt_amount(item, amount)} {item.name}, "
            f"{services.fmt_amount(item, left)} left"
        )
    return ToolResult(True, "; ".join(done) + ".")


def _set_stock(ctx: ToolContext, args: SetStockArgs) -> ToolResult:
    for line in args.items:
        why = _guard(ctx, line.amount)
        if why:
            return ToolResult(False, f"{line.name}: {why} A rough word like half goes in rough.")
        if line.amount is None and line.rough is None:
            return ToolResult(False, f"{line.name}: give amount or rough.")
    at = _when(ctx, args)
    done = []
    try:
        for line in args.items:
            item, new = services.get_or_make(
                NewItem(line.name, line.kind, line.section, line.kept_in, line.unit)
            )
            if line.amount is not None:
                amount = services.to_units(item, line.amount, line.unit)
            elif line.rough == "empty":
                amount = 0.0
            else:
                amount = services.to_units(item, services.ROUGH[line.rough], "pack")
            services.add_move(item, Move.Kind.CHECKED, amount, at, entry=ctx.entry)
            done.append(
                f"{item.name}: {services.fmt_amount(item, amount)}" + (" (new)" if new else "")
            )
    except StockError as exc:
        return ToolResult(False, str(exc) + (f" Saved so far: {', '.join(done)}." if done else ""))
    return ToolResult(True, "In stock now: " + "; ".join(done) + ".")


def _set_item(ctx: ToolContext, args: SetItemArgs) -> ToolResult:
    why = _guard(ctx, args.keep_at_least, args.pack_size)
    if why:
        return ToolResult(False, why)
    item = services.find(args.name)
    if item is None:
        return ToolResult(False, f"No stock item called {args.name!r}. Call find_stock.")
    keep(ctx, item, label=f"Changed stock item {item.name}")
    try:
        _set_pack(item, args.pack_size, args.pack_unit, args.pack_label)
        if args.keep_at_least is not None:
            unit = args.keep_unit or ("pack" if item.pack_size else "")
            item.keep_at_least = services.to_units(item, args.keep_at_least, unit) or None
        if args.section:
            section = services.section_named(args.section)
            if section is None:
                return ToolResult(
                    False, f"No section {args.section!r}: {services.sections_line()}."
                )
            item.section = section
        if args.shelf_days:
            item.shelf_days = args.shelf_days
        if args.rename:
            item.name = args.rename
        item.save()
    except StockError as exc:
        return ToolResult(False, str(exc))
    return ToolResult(True, "Saved: " + services.describe_item(item))


def _add_to_list(ctx: ToolContext, args: AddToListArgs) -> ToolResult:
    from trackers.stock import shopping

    why = _guard(ctx, *(line.amount for line in args.items))
    if why:
        return ToolResult(False, why)
    done = []
    try:
        for line in args.items:
            item = services.find(line.name)
            amount = None
            if item is not None and line.amount is not None:
                amount = services.to_units(item, line.amount, line.unit or "pack")
            added = shopping.add(line.name, amount, entry=ctx.entry, job=ctx.job)
            done.append(added.name)
    except StockError as exc:
        return ToolResult(False, str(exc))
    return ToolResult(True, "On the shopping list: " + ", ".join(done))


def _find_stock(ctx: ToolContext, args: FindStockArgs) -> ToolResult:
    items = StockItem.objects.select_related("section")
    if args.search:
        words = services.singular(services.normalise(args.search)).split()
        for word in words:
            items = items.filter(key__contains=word[:5])
    items = list(items[:80])
    if not items:
        return ToolResult(
            True, "Nothing in stock matches." if args.search else "No stock items yet."
        )
    from trackers.stock import forecast

    have = services.levels(items)
    outlook = forecast.outlooks(ctx.today, items)
    lines = []
    for i in items:
        text = services.describe_item(i, have.get(i.pk, 0.0))
        o = outlook[i.pk]
        if o.runs_out and have.get(i.pk, 0.0) > 0:
            text += f", runs out about {o.runs_out:%a %d %b}"
        if o.use_by:
            text += f", use by {o.use_by:%a %d %b}"
        lines.append(text)
    return ToolResult(True, f"{len(items)} item{'' if len(items) == 1 else 's'}.", {"items": lines})


def _find_moves(ctx: ToolContext, args: FindMovesArgs) -> ToolResult:
    since = days.day_start(ctx.today - timedelta(days=args.days - 1))
    moves = list(Move.objects.filter(at__gte=since).select_related("item")[:60])
    if not moves:
        return ToolResult(True, f"No stock changes in the last {args.days} days.")
    return ToolResult(
        True,
        f"{len(moves)} change{'' if len(moves) == 1 else 's'}, newest first.",
        {"moves": [f"[id {m.pk}] {services.describe_move(m)}" for m in moves]},
    )


def _delete_move(ctx: ToolContext, args: MoveIdArgs) -> ToolResult:
    move = Move.objects.select_related("item").filter(pk=args.move_id).first()
    if move is None:
        raise ValueError(f"No stock change has id {args.move_id}. Use find_moves to get the id.")
    text = services.describe_move(move)
    keep(ctx, move, label=f"Deleted: {text}")
    move.delete()
    return ToolResult(True, f"Deleted {text}", {"move_id": args.move_id})


def _mock_counts(s: dict) -> dict:
    """MOCK: the demo has no food near its use-by date, so add two to show the look."""
    if not any(c["kind"] == "use" for c in s["count"]):
        s["count"] = sorted(
            s["count"]
            + [
                {"name": "spinach", "days": 1, "kind": "use", "sample": True},
                {"name": "chicken thighs", "days": 2, "kind": "use", "sample": True},
            ],
            key=lambda c: (c["days"], c["kind"] != "use"),
        )
    s["runs"] = [c for c in s["count"] if c["kind"] != "use"][:4]
    s["uses"] = [c for c in s["count"] if c["kind"] == "use"][:4]
    return s


class StockTracker(Tracker):
    slug = "stock"
    name = "Stock"
    version = "0.6.0"
    icon = "package"
    menu_url = "stock:list"
    dashboard_order = 70
    note_amounts = True
    description = (
        "What's in the house: food and household things (soap, batteries, toilet roll) "
        "bought, used up, thrown away, or counted. Not what was eaten (that is Meals)."
    )
    analyse_hint = (
        'one task per entry with every item in it. "Bought milk and bread" or a shop list '
        'is one stock task. "Had toast" is meals only; "finished the milk in my tea" is '
        "stock (and water for the tea)."
    )
    guidance = """Stock rules:
- Items are generic and singular, with no brand or pack size in the name: \
"semi-skimmed milk", "egg", "washing-up liquid". A brand goes in brand.
- Use the names in "Kept in stock" when one fits, so items aren't doubled."""
    change_guidance = """- Bought things: log_purchase, one line per thing. No amount given means \
one pack: leave amount out ("bought milk", "got some eggs"). Put a number in amount only \
when the person gave one ("2 pints of milk": amount 2, unit pint; "a dozen eggs": 12 item; \
"3 tins of beans": 3 tin).
- A NEW item (not in "Kept in stock") needs kind, kept_in, section and shelf_days. Pick \
the section and estimate shelf_days yourself; never ask about them. A use-by date the \
person gives goes in use_by.
- Used up or finished something: log_use. "Finished the rice" = all. "Used a tin of \
tomatoes" = leave amount out (one pack). Thrown away, gone off or spilt: thrown_away.
- Counting what's there ("about half a bag of pasta left", "3 eggs left", "out of \
bin bags"): set_stock. A number goes in amount; a rough word goes in rough.
- "Always keep 2 milk", "keep a spare pack of batteries": set_item keep_at_least.
- "Need to get batteries", "add a birthday card to the shopping list": add_to_list. It \
buys nothing; Finish shop on the list logs what was bought.
- A pack size the person gave ("the big 2 l bottles") goes in pack_size and pack_unit.
- When a tool says an item has no pack size, call ask_user how much one pack holds.
- A receipt: each line's name is as printed ("TESCO SS MILK 2.272L"). Log it as the \
generic item ("semi-skimmed milk") with receipt_line, its brand and pack size if the \
line shows them. The line's quantity, weight and price are used for you: leave \
amount and price out unless the line needs more (a 4-pack: amount 4, unit item).
- To correct something, call find_moves, then delete_move, then log it again."""

    def tools(self) -> list[Tool]:
        return [
            Tool(
                "log_purchase", "Record things bought, into stock.", LogPurchaseArgs, _log_purchase
            ),
            Tool(
                "log_use",
                "Record things used up or thrown away, out of stock.",
                LogUseArgs,
                _log_use,
            ),
            Tool(
                "set_stock",
                "Record how much of something is left, from a count.",
                SetStockArgs,
                _set_stock,
            ),
            Tool(
                "set_item",
                "Change a stock item: keep-at-least level, pack size, section or name.",
                SetItemArgs,
                _set_item,
            ),
            Tool("delete_move", "Delete one stock change, by id.", MoveIdArgs, _delete_move),
            Tool(
                "add_to_list",
                "Put things on the shopping list (to buy next shop). Logs nothing bought.",
                AddToListArgs,
                _add_to_list,
            ),
            Tool(
                "skip_receipt_lines",
                "Mark receipt lines that aren't stock (bag charges, deposits, services).",
                SkipLinesArgs,
                _skip_lines,
            ),
            Tool(
                "find_stock",
                "List stock items with what's left and their ids.",
                FindStockArgs,
                _find_stock,
                kind="read",
            ),
            Tool(
                "find_moves",
                "List recent stock changes (bought, used, counted) with their ids, newest first.",
                FindMovesArgs,
                _find_moves,
                kind="read",
            ),
        ]

    def context(self, ctx: ToolContext) -> str:
        items = list(StockItem.objects.select_related("section")[:150])
        have = services.levels(items)
        lines = ["Shop sections: " + services.sections_line()]
        if items:
            lines.append(
                "Kept in stock: "
                + "; ".join(
                    f"{i.name} ({services.fmt_amount(i, have.get(i.pk, 0.0))})" for i in items
                )
            )
        else:
            lines.append("Kept in stock: nothing yet")
        return "\n".join(lines)

    def entry_records(self, entry) -> list[EntryRecord]:
        from trackers.stock.models import ListAdd

        moves = Move.objects.filter(source_entry=entry).select_related("item")
        found = [EntryRecord(services.describe_move(m), m.item.get_absolute_url()) for m in moves]
        url = reverse("stock:shopping")
        found += [
            EntryRecord(f"Put {a.name} on the shopping list", url)
            for a in ListAdd.objects.filter(source_entry=entry)
        ]
        return found

    def undo_entry(self, entry) -> int:
        return services.undo_entry(entry)

    def claim_records(self, entry, job) -> None:
        services.claim_records(entry, job)

    def undo_job(self, job) -> int:
        return services.undo_job(job)

    def dashboard_widget(self, request, today: date) -> Widget:
        """MOCK (8.6): ?card=a..f on the dashboard picks the Stock card's look."""
        from trackers.stock import page

        v = request.GET.get("card") if request.GET.get("card") in tuple("abcdefghi") else "g"
        return Widget(
            "stock/_widget_mock.html",
            reverse("stock:list"),
            context={"v": v, "s": _mock_counts(page.summary(today))},
        )

    def attention(self, today: date) -> list[Attention]:
        from trackers.stock import forecast

        url = reverse("stock:list")
        found = []
        for item, have in services.running_low():
            if have <= 0:
                text = f"Out of {item.name}"
            else:
                text = f"Running low on {item.name}: {services.fmt_amount(item, have)} left"
            found.append(
                Attention(
                    text,
                    f"{url}#item-{item.pk}",
                    when=Attention.TODAY if have <= 0 else Attention.WEEK,
                    key=f"stock.low.{item.pk}",
                )
            )
        for o in forecast.outlooks(today).values():
            link = f"{url}#item-{o.item.pk}"
            if o.gone_off(today):
                found.append(
                    Attention(
                        f"Check the {o.item.name}: it was to be used by {o.use_by:%a %d %b}",
                        link,
                        when=Attention.TODAY,
                        key=f"stock.off.{o.item.pk}",
                    )
                )
            elif o.use_soon(today):
                by = "today" if o.use_by == today else f"by {o.use_by:%a}"
                found.append(
                    Attention(
                        f"Use the {o.item.name} soon ({by})",
                        link,
                        when=Attention.TODAY if o.use_by == today else Attention.WEEK,
                        key=f"stock.soon.{o.item.pk}",
                    )
                )
        return found
