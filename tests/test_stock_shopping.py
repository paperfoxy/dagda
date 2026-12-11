"""Shopping list and Finish shop (Phase 8.5): ticks fill the basket and log nothing;
Finish shop logs the basket and the receipt together, each thing once."""

from datetime import date, datetime, timedelta

import pytest
from django.urls import reverse
from django.utils import timezone

from agent.contract import ToolContext
from journal.models import Entry, Job
from trackers.stock import forecast, services, shopping, trips
from trackers.stock.models import (
    ListAdd,
    Move,
    ReceiptName,
    Section,
    ShoppingPrefs,
    StockItem,
    Trip,
)
from trackers.stock.tracker import StockTracker

pytestmark = pytest.mark.django_db

TODAY = date(2026, 12, 9)


def _at(day, hour=12):
    return timezone.make_aware(datetime.combine(day, datetime.min.time()).replace(hour=hour))


def _item(name, section="Dairy and eggs", unit="count", pack=None, label="", keep=None):
    return StockItem.objects.create(
        name=name,
        unit=unit,
        pack_size=pack,
        pack_label=label,
        keep_at_least=keep,
        section=Section.objects.get(name=section),
    )


def _milk():
    return _item("semi-skimmed milk", unit="ml", pack=2272, label="bottle", keep=2272)


def _rows(cover=3):
    return shopping.rows(TODAY, cover, Trip.current())


def test_list_has_low_items_runouts_and_adds_by_section():
    milk = _milk()  # none in stock: below its level
    egg = _item("egg")
    start = TODAY - timedelta(days=13)
    services.add_move(egg, Move.Kind.BOUGHT, 14, _at(start))
    for d in range(14):  # one a day: 1 left runs out tomorrow
        services.add_move(egg, Move.Kind.USED, 1, _at(start + timedelta(days=d), 20))
    services.add_move(egg, Move.Kind.BOUGHT, 2, _at(TODAY, 9))
    shopping.add("birthday card")
    found = {r.key: r for r in _rows()}
    assert found[f"i{milk.pk}"].reason == "out" and found[f"i{milk.pk}"].buy_text == "1 bottle"
    assert found[f"i{egg.pk}"].reason.startswith("runs out")
    card = next(r for r in found.values() if r.name == "birthday card")
    assert card.section == "Other" and card.item is None and card.reason == "you added"
    assert [r.section for r in _rows()][-1] == "Other"


def test_cover_window_changes_what_is_listed():
    rice = _item("rice", section="Cupboard", unit="g", pack=1000, label="bag")
    start = TODAY - timedelta(days=13)
    services.add_move(rice, Move.Kind.BOUGHT, 1400, _at(start))
    for d in range(14):  # 100 g a day: 0 left... then 500 bought
        services.add_move(rice, Move.Kind.USED, 100, _at(start + timedelta(days=d), 20))
    services.add_move(rice, Move.Kind.BOUGHT, 500, _at(TODAY, 9))  # 5 days left
    assert not any(r.item == rice for r in _rows(3))
    assert any(r.item == rice for r in _rows(7))


def test_ticks_fill_the_basket_and_log_nothing():
    milk = _milk()
    row = next(r for r in _rows() if r.item == milk)
    shopping.toggle(row)
    assert Move.objects.count() == 0
    trip = Trip.current()
    assert trip.ticks.get().amount == 2272
    row = next(r for r in _rows() if r.item == milk)
    assert row.tick is not None
    shopping.toggle(row)
    assert not trip.ticks.exists()


def test_finish_without_receipt_logs_ticks_once_and_clears_adds():
    milk = _milk()
    shopping.add("birthday card")
    shopping.add("bin bag")  # not ticked: stays on the list
    for row in _rows():
        if row.name in ("semi-skimmed milk", "birthday card"):
            shopping.toggle(row)
    trip = trips.finish(Trip.current())
    assert trip.entry.source == Entry.Source.SHOP
    move = Move.objects.get()
    assert move.item == milk and move.amount == 2272 and move.source_entry == trip.entry
    assert Trip.current() is None
    left = [r.name for r in _rows()]
    assert "birthday card" not in left and "bin bag" in left
    assert "semi-skimmed milk" not in left  # back above its level


TESCO = """TESCO Stores Ltd
TESCO SEMI SKIMMED MILK 2.272L     £1.65
WHOLEMEAL LOAF 800G                £1.15
DARK CHOC 100G                     £1.10
CARRIER BAG                        £0.10
TOTAL                              £4.00
"""


def test_finish_with_receipt_counts_each_thing_once():
    milk = _milk()
    bread = _item("wholemeal bread", section="Bakery", keep=1)
    beans = _item("baked beans", section="Cupboard", keep=2)
    ReceiptName.objects.create(key="tesco semi skimmed milk 2.272l", item=milk, amount=2272)
    for row in _rows():
        shopping.toggle(row)  # milk, bread, beans
    trip = Trip.current()
    p = trips.plan(trip, TESCO)
    by_text = {line.text: line for line in p.lines}
    assert by_text["TESCO SEMI SKIMMED MILK 2.272L"].how == "ticked + receipt"
    loaf = by_text["WHOLEMEAL LOAF 800G"]
    assert not loaf.known and loaf.tick.item == bread  # guessed from the words
    assert [t.item for t in p.left] == [beans]
    form = {f"line_{loaf.place}": str(loaf.tick.pk), f"line_{by_text['CARRIER BAG'].place}": "skip"}
    trip = trips.finish(trip, TESCO, form=form)
    moves = {m.item.name: m for m in Move.objects.all()}
    assert set(moves) == {"semi-skimmed milk", "wholemeal bread", "baked beans"}
    assert moves["semi-skimmed milk"].price_pence == 165
    assert moves["wholemeal bread"].price_pence == 115 and moves["wholemeal bread"].amount == 1
    assert moves["baked beans"].price_pence is None
    assert Move.objects.count() == 3
    # The loaf is learned; dark chocolate goes to brigit; the bag is not stock.
    assert ReceiptName.objects.filter(key="wholemeal loaf 800g", item=bread).exists()
    assert ReceiptName.objects.get(key="carrier bag").skip
    job = Job.objects.get(entry=trip.entry)
    assert "DARK CHOC" in job.instruction and "LOAF" not in job.instruction
    assert trip.receipt.entry == trip.entry


def test_undoing_the_shop_entry_takes_the_moves_back():
    _milk()
    for row in _rows():
        shopping.toggle(row)
    trip = trips.finish(Trip.current())
    StockTracker().undo_entry(trip.entry)
    assert Move.objects.count() == 0


def test_add_to_list_tool_and_undo():
    _milk()
    entry = Entry.objects.create(text="need milk and a birthday card")
    ctx = ToolContext(now=timezone.make_aware(datetime(2026, 12, 9, 18)), entry=entry)
    tool = next(t for t in StockTracker().tools() if t.name == "add_to_list")
    r = tool.handler(
        ctx,
        tool.args.model_validate({"items": [{"name": "milk"}, {"name": "birthday card"}]}),
    )
    assert r.ok, r.message
    assert ListAdd.objects.filter(source_entry=entry).count() == 2
    guessed = tool.handler(
        ctx, tool.args.model_validate({"items": [{"name": "milk", "amount": 3}]})
    )
    assert not guessed.ok  # no number was typed
    StockTracker().undo_entry(entry)
    assert not ListAdd.objects.exists()


def test_levels_step_and_suggestion():
    milk = _milk()
    shopping.step_level(milk, 1)
    assert milk.keep_at_least == 4544
    shopping.step_level(milk, -1)
    shopping.step_level(milk, -1)
    assert milk.keep_at_least is None
    start = TODAY - timedelta(days=24)
    services.add_move(milk, Move.Kind.BOUGHT, 11360, _at(start))
    for d in range(25):
        services.add_move(milk, Move.Kind.USED, 300, _at(start + timedelta(days=d), 20))
    o = forecast.outlooks(TODAY)[milk.pk]
    assert o.days_seen >= 21
    [s] = shopping.suggestions(TODAY)
    assert s["item"] == milk and s["text"] == "1 bottle"


def test_pages_tick_and_finish(client, django_user_model):
    client.force_login(django_user_model.objects.create_user("ben", password="pw"))
    milk = _milk()
    page = client.get(reverse("stock:shopping"))
    assert page.status_code == 200 and b"semi-skimmed milk" in page.content
    r = client.post(reverse("stock:shopping_tick", args=[f"i{milk.pk}"]), HTTP_HX_REQUEST="true")
    assert b"is-ticked" in r.content and b"1 in the basket" in r.content
    client.post(reverse("stock:shopping_cover"), {"dir": "up"})
    assert ShoppingPrefs.get().cover_days == 4
    client.post(reverse("stock:shopping_add"), {"text": "batteries"})
    assert ListAdd.objects.filter(name="batteries").exists()
    read = client.post(reverse("stock:shopping_finish"), {"text": TESCO, "action": "read"})
    assert b"What gets logged" in read.content and b"ticked + receipt" not in read.content
    saved = client.post(reverse("stock:shopping_finish"), {"text": "", "action": "save"})
    assert saved.status_code == 302
    assert Move.objects.get().item == milk


def test_stock_page_ledger_levels_and_prices(client, django_user_model):
    from trackers.stock import page

    client.force_login(django_user_model.objects.create_user("ben", password="pw"))
    milk = _milk()  # keep 1 bottle
    services.add_move(milk, Move.Kind.BOUGHT, 2272, _at(TODAY - timedelta(days=9)), price_pence=150)
    services.add_move(milk, Move.Kind.BOUGHT, 2272, _at(TODAY - timedelta(days=2)), price_pence=165)
    [row] = page.rows(TODAY)
    assert row.fill == 100 and row.keep_at == 50 and not row.low
    assert row.price == "£1.65" and row.trend == 1 and row.spark
    s = page.summary(TODAY)
    assert s["spent"] == 3.15 and s["to_get"] == 0
    r = client.get(reverse("stock:list"))
    assert r.status_code == 200 and b"stp-ledger" in r.content and b"semi-skimmed milk" in r.content


def test_dashboard_card_places_runs_out_and_use_up_on_their_day(rf):
    egg = _item("egg", keep=None)
    egg.shelf_days = 3
    egg.save()
    start = TODAY - timedelta(days=13)
    services.add_move(egg, Move.Kind.BOUGHT, 20, _at(start))
    for d in range(14):
        services.add_move(egg, Move.Kind.USED, 1, _at(start + timedelta(days=d), 20))
    services.add_move(egg, Move.Kind.BOUGHT, 2, _at(TODAY - timedelta(days=1), 9))
    widget = StockTracker().dashboard_widget(rf.get("/"), TODAY)
    pins = widget.context["pins"]
    assert {(p["name"], p["kind"]) for p in pins} >= {("egg", "use")}
    assert all(p["days"] <= 6 and 0 <= p["at"] < 100 for p in pins)
    assert widget.context["week"][0] == TODAY and len(widget.context["week"]) == 7
