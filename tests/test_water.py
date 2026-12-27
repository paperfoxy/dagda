import pathlib
from datetime import datetime

import pytest
from django.urls import reverse
from django.utils import timezone

from agent.contract import ToolContext
from journal.models import Entry, water_goal_ml
from trackers.water import services
from trackers.water.models import Container, Drink
from trackers.water.tracker import WaterTracker

pytestmark = pytest.mark.django_db

NOW = datetime(2026, 12, 6, 14, 0)


@pytest.fixture
def measured():
    sizes = {"glass": 300, "bottle": 750, "mug": 350, "big mug": 450}
    for name, ml in sizes.items():
        Container.objects.filter(name=name).update(ml=ml)


def _ctx(text):
    entry = Entry.objects.create(text=text)
    Entry.objects.filter(pk=entry.pk).update(created_at=timezone.make_aware(NOW))
    entry.refresh_from_db()
    return ToolContext(now=timezone.make_aware(NOW), entry=entry)


def _run(name, ctx, **arguments):
    tool = next(t for t in WaterTracker().tools() if t.name == name)
    return tool.handler(ctx, tool.args.model_validate(arguments))


def test_ben_s_containers_are_seeded_unmeasured():
    names = list(Container.objects.values_list("name", flat=True))
    assert names == ["glass", "bottle", "mug", "big mug"]
    assert not Container.objects.filter(ml__isnull=False).exists()


def test_a_container_logs_its_measured_size(measured):
    result = _run("log_drink", _ctx("2 big mugs of tea"), kind="tea", container="big mugs", count=2)
    assert result.ok, result.message
    d = Drink.objects.get()
    assert d.ml == 900 and d.kind == "tea" and d.container.name == "big mug"
    assert "900 ml that day" in result.message


def test_unmeasured_container_means_ask():
    result = _run("log_drink", _ctx("glass of water"), container="glass")
    assert not result.ok and "ask_user" in result.message
    assert not Drink.objects.exists()


def test_typed_amounts_and_pints():
    assert _run("log_drink", _ctx("drank 500ml of water"), amount=500, unit="ml").ok
    assert _run("log_drink", _ctx("1.5 litres today"), amount=1.5, unit="l").ok
    assert _run("log_drink", _ctx("a pint of water"), amount=1, unit="pint").ok
    assert sorted(Drink.objects.values_list("ml", flat=True)) == [500, 568, 1500]


def test_made_up_amounts_are_refused():
    result = _run("log_drink", _ctx("had some water"), amount=250, unit="ml")
    assert not result.ok
    assert not Drink.objects.exists()


def test_find_delete_and_undo(measured):
    ctx = _ctx("glass of water")
    _run("log_drink", ctx, container="glass")
    d = Drink.objects.get()
    assert f"[id {d.pk}]" in _run("find_drinks", ctx).data["drinks"][0]
    assert services.undo_entry(ctx.entry) == 1
    _run("log_drink", ctx, container="glass")
    assert _run("delete_drink", ctx, drink_id=Drink.objects.get().pk).ok
    assert not Drink.objects.exists()


def test_day_total_follows_the_dagda_day(measured):
    late = _ctx("glass of water")
    _run("log_drink", late, container="glass", time="01:30")  # small hours: counts to today
    assert services.day_total(late.today) == 300


def test_button_quick_action(measured, client):
    from devices.models import Device

    device, token = Device.create_with_token(
        "Water button", allow_entries=False, actions=["water.drink"]
    )
    response = client.post(
        reverse("api_quick", args=["water.drink"]),
        {"container": "bottle"},
        content_type="application/json",
        HTTP_AUTHORIZATION=f"Bearer {token}",
    )
    assert response.status_code in (200, 201), response.content
    d = Drink.objects.get()
    assert d.ml == 750 and d.source == "button"


def test_settings_saves_goal_and_sizes(logged_in, user):
    glass = Container.objects.get(name="glass")
    response = logged_in.post(
        reverse("settings_section", args=["you"]), {f"container_{glass.pk}": "310"}
    )
    assert response.status_code == 302
    logged_in.post(reverse("goals:set"), {"metric": "water", "target": "3000"})
    assert water_goal_ml(user) == 3000
    glass.refresh_from_db()
    assert glass.ml == 310
    bad = logged_in.post(reverse("settings_section", args=["you"]), {f"container_{glass.pk}": "9"})
    assert bad.status_code == 200 and "between 20 and 5000 ml" in bad.content.decode()


def test_routing_counts_tea_with_meals():
    tracker = WaterTracker()
    assert "Tea drunk with a meal" in tracker.analyse_hint
    assert "Not coffee" in tracker.description


def _strip(logged_in):
    return logged_in.get(reverse("meals:today")).content.decode()


def test_day_page_strip_counts_in_glasses(logged_in, user):
    from dagda import days
    from trackers.meals.views import water_gauge

    today = days.today()
    # No glass size yet: 250 ml segments, 2500 ml goal = 10 segments.
    g = water_gauge(today, user)
    assert g["step"] == 250 and len(g["segments"]) == 10 and g["mark"] is None
    assert "ws-segs" in _strip(logged_in)
    Container.objects.filter(name="glass").update(ml=300)
    Drink.objects.create(drunk_at=timezone.now(), ml=600)
    g = water_gauge(today, user)
    # 2500 / 300 = 8.3, so 9 segments; under the goal there's no line and nothing red.
    assert g["step"] == 300 and len(g["segments"]) == 9
    assert [s["lit"] for s in g["segments"]][:3] == [True, True, False]
    assert g["mark"] is None
    assert g["per"] == "a glass (300 ml)"
    assert not any(s["over"] for s in g["segments"])


def test_strip_goes_past_the_goal(user):
    from dagda import days
    from trackers.meals.views import water_gauge

    Drink.objects.create(drunk_at=timezone.now(), ml=3000)
    g = water_gauge(days.today(), user)
    assert len(g["segments"]) == 12 and g["percent"] == 120
    assert all(s["lit"] for s in g["segments"])
    # past the goal: the line marks 2500 of 3000 and the last two segments are red
    assert g["mark"] == round(2500 / 3000 * 100, 2)
    assert [s["over"] for s in g["segments"]] == [False] * 10 + [True] * 2


def test_dashboard_meals_card_has_the_strip(logged_in):
    page = logged_in.get(reverse("dashboard")).content.decode()
    assert "meals-widget has-water" in page and "ws-segs" in page
    assert (
        ".meals-widget .ws-of { display: none; }"
        in pathlib.Path("static/css/dagda.css").read_text()
    )


def test_a_cup_is_the_mug_and_the_last_button_leaves_it_blank(measured):
    """Review 4 P1/P2: "a cup of tea" found no container, and the estimate button was
    offered but every estimate refused."""
    from agent.prompts import LEAVE_BLANK
    from trackers.water.tracker import WaterTracker

    assert services.find_container("cup").name == "mug"
    assert WaterTracker.fallback_choice == LEAVE_BLANK
