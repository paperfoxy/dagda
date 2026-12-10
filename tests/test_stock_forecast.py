"""Forecasts (Phase 8.4): use rates, run-out dates, use-by and use-soon, in Python."""

from datetime import date, datetime, timedelta

import pytest
from django.utils import timezone

from agent.contract import ToolContext
from journal.models import Entry
from trackers.stock import forecast, services
from trackers.stock.models import Move, Section, StockItem
from trackers.stock.tracker import StockTracker

pytestmark = pytest.mark.django_db

TODAY = date(2026, 12, 9)


def _at(day, hour=12):
    return timezone.make_aware(datetime.combine(day, datetime.min.time()).replace(hour=hour))


def _item(name="semi-skimmed milk", unit="ml", pack=2272, shelf=7):
    return StockItem.objects.create(
        name=name,
        unit=unit,
        pack_size=pack,
        pack_label="bottle",
        shelf_days=shelf,
        section=Section.objects.get(name="Dairy and eggs"),
    )


def test_use_rate_and_run_out_date():
    milk = _item()
    start = TODAY - timedelta(days=13)
    services.add_move(milk, Move.Kind.BOUGHT, 4544, _at(start, 9))
    for d in range(14):  # 300 ml a day
        services.add_move(milk, Move.Kind.USED, 300, _at(start + timedelta(days=d), 20))
    o = forecast.outlooks(TODAY)[milk.pk]
    assert o.have == 4544 - 14 * 300
    assert o.per_day == pytest.approx(300, rel=0.05)
    assert o.runs_out == TODAY + timedelta(days=1)


def test_no_rate_without_a_week_of_history():
    milk = _item()
    services.add_move(milk, Move.Kind.BOUGHT, 2272, _at(TODAY - timedelta(days=2)))
    services.add_move(milk, Move.Kind.USED, 500, _at(TODAY - timedelta(days=1)))
    o = forecast.outlooks(TODAY)[milk.pk]
    assert o.per_day is None and o.runs_out is None


def test_a_stock_check_that_finds_less_counts_as_used():
    rice = _item("rice", unit="g", pack=1000, shelf=None)
    services.add_move(rice, Move.Kind.BOUGHT, 2000, _at(TODAY - timedelta(days=13)))
    services.add_move(rice, Move.Kind.CHECKED, 600, _at(TODAY))
    o = forecast.outlooks(TODAY)[rice.pk]
    assert o.per_day == pytest.approx(1400 / 14, rel=0.05)


def test_use_by_from_shelf_life_takes_oldest_first():
    milk = _item(shelf=7)
    services.add_move(milk, Move.Kind.BOUGHT, 2272, _at(TODAY - timedelta(days=6)))
    services.add_move(milk, Move.Kind.BOUGHT, 2272, _at(TODAY - timedelta(days=1)))
    o = forecast.outlooks(TODAY)[milk.pk]
    assert o.use_by == TODAY + timedelta(days=1) and o.use_soon(TODAY)
    # Using the old bottle up moves the date to the new one.
    services.add_move(milk, Move.Kind.USED, 2272, _at(TODAY, 8))
    o = forecast.outlooks(TODAY)[milk.pk]
    assert o.use_by == TODAY + timedelta(days=6) and not o.use_soon(TODAY)


def _ctx(text):
    entry = Entry.objects.create(text=text)
    Entry.objects.filter(pk=entry.pk).update(created_at=_at(TODAY, 18))
    entry.refresh_from_db()
    return ToolContext(now=_at(TODAY, 18), entry=entry)


def _run(tool_name, ctx, **arguments):
    tool = next(t for t in StockTracker().tools() if t.name == tool_name)
    return tool.handler(ctx, tool.args.model_validate(arguments))


def test_typed_use_by_and_estimated_shelf_life():
    r = _run(
        "log_purchase",
        _ctx("bought spinach, use by friday"),
        items=[
            {
                "name": "spinach",
                "kept_in": "count",
                "section": "Fruit and veg",
                "shelf_days": 5,
                "use_by": "friday",
            }
        ],
    )
    assert r.ok, r.message
    spinach = services.find("spinach")
    assert spinach.shelf_days == 5
    assert Move.objects.get().use_by == date(2026, 12, 11)  # the coming Friday
    found = _run("find_stock", _ctx("spinach?"), search="spinach")
    assert "use by Fri 11 Dec" in found.data["items"][0]


def test_needs_doing_lists_use_soon_and_gone_off():
    milk = _item(shelf=7)
    services.add_move(milk, Move.Kind.BOUGHT, 2272, _at(TODAY - timedelta(days=7)))
    bread = _item("bread", unit="count", pack=None, shelf=5)
    services.add_move(bread, Move.Kind.BOUGHT, 1, _at(TODAY - timedelta(days=8)))
    texts = {a.text: a.when for a in StockTracker().attention(TODAY)}
    assert texts["Use the semi-skimmed milk soon (today)"] == "today"
    assert "Check the bread: it was to be used by Sun 06 Dec" in texts


def test_batch_portions_keep_three_days():
    from trackers.meals import services as meals
    from trackers.meals.services import FoodValues
    from trackers.stock import meal_sync

    food, _ = meals.save_food(
        "Chilli", FoodValues(kcal=1, protein_g=0, carbs_g=0, fat_g=0), estimate=False
    )
    food.is_recipe = True
    food.save()
    meal_sync.cook(food, [], 4, _at(TODAY, 18))
    o = forecast.outlooks(TODAY)[StockItem.objects.get(food=food).pk]
    assert o.use_by == TODAY + timedelta(days=3)


def test_suggested_level_rounds_to_packs():
    milk = _item()
    o = forecast.Outlook(milk, per_day=400)
    assert forecast.suggested_level(o) == 2272
    eggs = forecast.Outlook(_item("egg", unit="count", pack=None), per_day=1.5)
    assert forecast.suggested_level(eggs) == 6
