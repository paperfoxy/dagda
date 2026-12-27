from datetime import datetime

import pytest
from django.urls import reverse
from django.utils import timezone

from agent.contract import ToolContext
from journal.models import Clarification, Entry, Job, Profile, body_weight_kg
from trackers.weight import services
from trackers.weight.models import WeighIn
from trackers.weight.tracker import WeightTracker

pytestmark = pytest.mark.django_db

NOW = datetime(2026, 12, 6, 8, 30)


def _ctx(text="weighed 130.2kg, fat 55kg, muscle 37kg, water 43.2%"):
    entry = Entry.objects.create(text=text)
    Entry.objects.filter(pk=entry.pk).update(created_at=timezone.make_aware(NOW))
    entry.refresh_from_db()
    return ToolContext(now=timezone.make_aware(NOW), entry=entry)


def _run(name, ctx=None, **arguments):
    tool = next(t for t in WeightTracker().tools() if t.name == name)
    return tool.handler(ctx or _ctx(), tool.args.model_validate(arguments))


def test_log_with_body_composition_at_entry_time():
    result = _run("log_weigh_in", weight=130.2, fat_kg=55, muscle_kg=37, water_pct=43.2)
    assert result.ok, result.message
    w = WeighIn.objects.get()
    assert w.weight_kg == 130.2 and w.fat_kg == 55 and w.muscle_kg == 37
    assert w.water_pct == 43.2 and w.metabolic_age is None
    assert timezone.localtime(w.measured_at).strftime("%H:%M") == "08:30"
    assert w.fat_pct == 42.2
    assert "fat 55 kg (42.2%)" in result.message
    assert body_weight_kg() == 130.2


def test_full_fitquest_card():
    text = (
        "fitquest: 130.2kg, fat 55kg, muscle 37kg, water 43.2% (intra 25.3%, extra 17.9%), "
        "metabolic age 40, 2000kcal"
    )
    result = _run(
        "log_weigh_in",
        _ctx(text),
        weight=130.2,
        fat_kg=55,
        muscle_kg=37,
        water_pct=43.2,
        water_intra_pct=25.3,
        water_extra_pct=17.9,
        metabolic_age=40,
        metabolic_rate_kcal=2000,
    )
    assert result.ok, result.message
    assert "intra 25.3%, extra 17.9%" in result.message
    assert "metabolic rate 2000 kcal" in result.message


def test_stone_and_pounds_convert_to_kg():
    result = _run("log_weigh_in", _ctx("13st 2lb this morning"), weight=13, unit="st", pounds=2)
    assert result.ok, result.message
    assert WeighIn.objects.get().weight_kg == pytest.approx(83.46, abs=0.01)


def test_fat_percent_is_stored_as_kg():
    _run("log_weigh_in", _ctx("82kg, 20% fat"), weight=82, fat_pct=20)
    assert WeighIn.objects.get().fat_kg == 16.4


def test_numbers_never_typed_are_refused():
    result = _run("log_weigh_in", _ctx("weighed 82kg"), weight=82, muscle_kg=35)
    assert not result.ok and "muscle_kg" in result.message
    result = _run("log_weigh_in", _ctx("weighed myself this morning"), weight=82)
    assert not result.ok and "ask_user" in result.message
    assert not WeighIn.objects.exists()


def test_a_number_from_an_answer_counts():
    ctx = _ctx("weighed myself at the gym")
    job = Job.objects.create(entry=ctx.entry, kind=Job.Kind.TASK, tracker="weight")
    Clarification.objects.create(
        job=job, question="What did you weigh?", answer="129.8", status="answered"
    )
    ctx = ToolContext(now=ctx.now, entry=ctx.entry, job=job)
    assert _run("log_weigh_in", ctx, weight=129.8).ok


def test_find_update_delete_and_undo():
    ctx = _ctx("weighed 82kg, then 81.5 after, fat 18kg")
    _run("log_weigh_in", ctx, weight=82)
    w = WeighIn.objects.get()
    found = _run("find_weigh_ins")
    assert f"[id {w.pk}]" in found.data["weigh_ins"][0]
    assert _run("update_weigh_in", ctx, weigh_in_id=w.pk, weight=81.5, fat_kg=18).ok
    w.refresh_from_db()
    assert w.weight_kg == 81.5 and w.fat_kg == 18
    assert _run("update_weigh_in", ctx, weigh_in_id=w.pk, clear=["fat_kg"]).ok
    w.refresh_from_db()
    assert w.fat_kg is None
    assert services.undo_entry(ctx.entry) == 1
    _run("log_weigh_in", ctx, weight=82)
    assert _run("delete_weigh_in", weigh_in_id=WeighIn.objects.get().pk).ok
    assert not WeighIn.objects.exists()


def test_latest_weigh_in_wins_for_calories(user):
    WeighIn.objects.create(
        user=user, measured_at=timezone.make_aware(datetime(2026, 12, 1, 8)), weight_kg=90
    )
    WeighIn.objects.create(
        user=user, measured_at=timezone.make_aware(datetime(2026, 12, 5, 8)), weight_kg=88
    )
    assert body_weight_kg(user) == 88
    assert body_weight_kg() == 88


def test_no_weigh_in_means_no_weight():
    assert body_weight_kg() is None


def test_settings_shows_latest_weigh_in_and_bmi(logged_in, user):
    WeighIn.objects.create(user=user, measured_at=timezone.now(), weight_kg=130.2)
    response = logged_in.post(reverse("settings_section", args=["you"]), {"height_cm": "175.2"})
    assert response.status_code == 302
    assert Profile.objects.get(user=user).height_cm == 175.2
    page = logged_in.get(reverse("settings_section", args=["you"])).content.decode()
    assert "130.2" in page and "BMI 42.4" in page
    assert 'name="body_weight_kg"' not in page


def test_routing_keeps_lifted_and_food_weights_out():
    description = WeightTracker().description
    assert "Never food weights or weights lifted" in description


def test_typed_body_composition_joins_the_phones_weigh_in():
    """Review 4 B3: typed after the scales synced, the numbers go onto the phone's row."""
    phone = WeighIn.objects.create(
        measured_at=timezone.make_aware(datetime(2026, 12, 6, 7, 50)),
        weight_kg=130.4,
        source=WeighIn.Source.DEVICE,
        external_key="hc:w-1",
    )
    result = _run("log_weigh_in", weight=130.2, fat_kg=55, muscle_kg=37)
    assert result.ok, result.message
    phone.refresh_from_db()
    assert WeighIn.objects.count() == 1
    assert (phone.weight_kg, phone.fat_kg, phone.muscle_kg) == (130.4, 55, 37)
