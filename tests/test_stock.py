"""Stock (Phase 8.1): items, moves and levels from typed text; Ben's 9 Dec answers."""

from datetime import date, datetime

import pytest
from django.urls import reverse
from django.utils import timezone

from agent.contract import ToolContext
from agent.prompts import ESTIMATE
from journal.models import Clarification, Entry, Job
from trackers.meals.models import Food
from trackers.stock import services
from trackers.stock.models import Move, Section, StockItem
from trackers.stock.tracker import StockTracker

pytestmark = pytest.mark.django_db

NOW = datetime(2026, 12, 9, 18, 0)


def _ctx(text, now=NOW):
    entry = Entry.objects.create(text=text)
    Entry.objects.filter(pk=entry.pk).update(created_at=timezone.make_aware(now))
    entry.refresh_from_db()
    return ToolContext(now=timezone.make_aware(now), entry=entry)


def _answered(ctx, answer):
    job = Job.objects.create(entry=ctx.entry, kind=Job.Kind.TASK, tracker="stock")
    Clarification.objects.create(job=job, question="?", answer=answer, status="answered")
    return ToolContext(now=ctx.now, entry=ctx.entry, job=job)


def _run(tool_name, ctx, **arguments):
    tool = next(t for t in StockTracker().tools() if t.name == tool_name)
    try:
        return tool.handler(ctx, tool.args.model_validate(arguments))
    except ValueError as exc:
        return type("R", (), {"ok": False, "message": str(exc)})()


def _have(name):
    return services.level(services.find(name))


def test_starter_sections_exist():
    names = list(Section.objects.values_list("name", flat=True))
    assert names[0] == "Fruit and veg" and "Toiletries" in names and len(names) == 9


def test_buying_new_items_with_and_without_amounts():
    ctx = _ctx("bought 2 pints of milk, a dozen eggs and some bin bags")
    r = _run(
        "log_purchase",
        ctx,
        items=[
            {
                "name": "semi-skimmed milk",
                "amount": 2,
                "unit": "pint",
                "kept_in": "ml",
                "section": "Dairy and eggs",
            },
            {
                "name": "eggs",
                "amount": 12,
                "unit": "item",
                "kept_in": "count",
                "section": "dairy & eggs",
            },
            {"name": "bin bag", "kind": "household", "kept_in": "count", "section": "Household"},
        ],
    )
    assert r.ok, r.message
    assert _have("semi-skimmed milk") == 2 * 568
    assert _have("egg") == 12  # plural typed, singular found
    assert _have("bin bags") == 1  # no amount: one
    assert services.find("bin bag").kind == "household"
    assert Move.objects.filter(source_entry=ctx.entry).count() == 3


def test_new_item_needs_a_section():
    r = _run("log_purchase", _ctx("bought rice"), items=[{"name": "rice", "kept_in": "g"}])
    assert not r.ok and "section" in r.message and "Cupboard" in r.message


def test_g_item_with_no_pack_size_asks():
    r = _run(
        "log_purchase",
        _ctx("bought rice"),
        items=[{"name": "rice", "kept_in": "g", "section": "Cupboard"}],
    )
    assert not r.ok and "pack size" in r.message and "ask_user" in r.message


def test_pack_size_then_one_pack_by_default():
    r = _run(
        "log_purchase",
        _ctx("bought a 1kg bag of rice"),
        items=[
            {
                "name": "rice",
                "kept_in": "g",
                "section": "Cupboard",
                "pack_size": 1,
                "pack_unit": "kg",
                "pack_label": "bag",
            }
        ],
    )
    assert r.ok, r.message
    rice = services.find("rice")
    assert rice.pack_size == 1000 and rice.pack_label == "bag"
    assert _have("rice") == 1000
    r = _run("log_purchase", _ctx("bought rice"), items=[{"name": "rice"}])
    assert r.ok and _have("rice") == 2000
    assert "2 bags" in services.fmt_amount(rice, 2000)


def test_amount_without_a_typed_number_is_refused():
    r = _run(
        "log_purchase",
        _ctx("bought milk"),
        items=[
            {"name": "milk", "amount": 2, "unit": "l", "kept_in": "ml", "section": "Dairy and eggs"}
        ],
    )
    assert not r.ok and "guess" in r.message
    assert not StockItem.objects.exists()


def test_estimate_answer_allows_a_pack_size():
    ctx = _answered(_ctx("bought rice"), ESTIMATE)
    r = _run(
        "log_purchase",
        ctx,
        items=[
            {
                "name": "rice",
                "kept_in": "g",
                "section": "Cupboard",
                "pack_size": 500,
                "pack_unit": "g",
            }
        ],
    )
    assert r.ok, r.message


def _stock_rice(grams_per_bag=1000, bags=2):
    _run(
        "log_purchase",
        _ctx(f"bought {bags} {grams_per_bag}g bags of rice"),
        items=[
            {
                "name": "rice",
                "amount": bags,
                "unit": "bag",
                "kept_in": "g",
                "section": "Cupboard",
                "pack_size": grams_per_bag,
                "pack_unit": "g",
                "pack_label": "bag",
            }
        ],
    )


def test_use_finish_throw_and_count():
    _stock_rice()
    assert _have("rice") == 2000
    assert _run(
        "log_use", _ctx("used 300g rice"), items=[{"name": "rice", "amount": 300, "unit": "g"}]
    ).ok
    assert _have("rice") == 1700
    assert _run("log_use", _ctx("used a bag of rice"), items=[{"name": "rice"}]).ok
    assert _have("rice") == 700
    assert _run(
        "set_stock",
        _ctx("about half a bag of rice left"),
        items=[{"name": "rice", "rough": "half"}],
    ).ok
    assert _have("rice") == 500
    assert _run(
        "log_use",
        _ctx("rice went mouldy, binned it"),
        items=[{"name": "rice", "all": True, "thrown_away": True}],
    ).ok
    assert _have("rice") == 0
    assert Move.objects.filter(kind="thrown").count() == 1


def test_use_of_unknown_item_is_refused():
    r = _run("log_use", _ctx("finished the jam"), items=[{"name": "jam", "all": True}])
    assert not r.ok and "find_stock" in r.message


def test_wrong_unit_is_explained():
    _stock_rice()
    r = _run("log_use", _ctx("used 1 l rice"), items=[{"name": "rice", "amount": 1, "unit": "l"}])
    assert not r.ok and "kept in g" in r.message


def test_keep_at_least_and_needs_doing():
    _run(
        "log_purchase",
        _ctx("bought 2 bottles of milk, 2 l each"),
        items=[
            {
                "name": "milk",
                "amount": 2,
                "unit": "bottle",
                "kept_in": "ml",
                "section": "Dairy and eggs",
                "pack_size": 2,
                "pack_unit": "l",
                "pack_label": "bottle",
            }
        ],
    )
    assert _run("set_item", _ctx("always keep 2 milk"), name="milk", keep_at_least=2).ok
    milk = services.find("milk")
    assert milk.keep_at_least == 4000
    assert StockTracker().attention(date(2026, 12, 9)) == []
    _run("log_use", _ctx("used a bottle of milk"), items=[{"name": "milk"}])
    [a] = StockTracker().attention(date(2026, 12, 9))
    assert a.text.startswith("Running low on milk") and a.when == "week"
    _run("set_stock", _ctx("out of milk"), items=[{"name": "milk", "rough": "empty"}])
    [a] = StockTracker().attention(date(2026, 12, 9))
    assert a.text == "Out of milk" and a.when == "today"


def test_food_item_links_to_meals_food():
    food = Food.objects.create(name="Egg", basis="serving", serving_label="1 egg", kcal=70)
    _run(
        "log_purchase",
        _ctx("bought 6 eggs"),
        items=[
            {
                "name": "eggs",
                "amount": 6,
                "unit": "item",
                "kept_in": "count",
                "section": "Dairy and eggs",
            }
        ],
    )
    assert services.find("egg").food == food


def test_brand_and_price_make_a_product():
    r = _run(
        "log_purchase",
        _ctx("bought Cravendale milk 2l for £1.65"),
        items=[
            {
                "name": "milk",
                "brand": "Cravendale",
                "amount": 2,
                "unit": "l",
                "price": 1.65,
                "kept_in": "ml",
                "section": "Dairy and eggs",
            }
        ],
    )
    assert r.ok, r.message
    move = Move.objects.get()
    assert move.price_pence == 165 and move.product.brand == "Cravendale"


def test_undo_removes_only_that_entrys_moves():
    _stock_rice()
    ctx = _ctx("used 300g rice")
    _run("log_use", ctx, items=[{"name": "rice", "amount": 300, "unit": "g"}])
    assert StockTracker().undo_entry(ctx.entry) == 1
    assert _have("rice") == 2000


def test_find_and_delete_move():
    _stock_rice()
    found = _run("find_moves", _ctx("what did I buy"), days=3)
    assert found.ok and "Bought 2 bags (2 kg) rice" in found.data["moves"][0]
    move = Move.objects.get()
    assert _run("delete_move", _ctx("that's wrong"), move_id=move.pk).ok
    assert _have("rice") == 0
    stock = _run("find_stock", _ctx("rice?"), search="rice")
    assert "rice: 0 bags" in stock.data["items"][0]


def test_context_lists_sections_and_items():
    _stock_rice()
    text = StockTracker().context(_ctx("x"))
    assert "Dairy and eggs" in text and "rice (2 bags (2 kg))" in text


def test_pages(client, django_user_model):
    user = django_user_model.objects.create_user("ben", password="pw")
    client.force_login(user)
    _stock_rice()
    StockItem.objects.filter(key="rice").update(keep_at_least=3000)
    page = client.get(reverse("stock:list"))
    assert page.status_code == 200 and b"rice" in page.content and b"Cupboard" in page.content
    # the Needs doing list is off the dashboard for now (Ben, 11 Dec); the attention stays
    dash = client.get(reverse("dashboard"))
    assert dash.status_code == 200 and b"Needs doing" not in dash.content
    texts = [a.text for a in StockTracker().attention(timezone.localdate())]
    assert any("Running low on rice" in t for t in texts)
