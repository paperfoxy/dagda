from datetime import datetime
from pathlib import Path

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.urls import reverse
from django.utils import timezone

from trackers.weight.importer import import_weigh_ins
from trackers.weight.models import WeighIn

pytestmark = pytest.mark.django_db

CSV = """date,time,weight_kg,fat_kg,muscle_kg,water_kg
2026-03-26,,132.48,56.22382,37.70238,57.23256
2026-04-03,07:15,131.5732,56.61674,36.52891,56.04105
"""


def test_import_rows_with_water_as_percent_and_noon_default():
    report = import_weigh_ins(CSV)
    assert (report.new, report.changed, report.skipped) == (2, 0, 0)
    first, second = WeighIn.objects.order_by("measured_at")
    assert timezone.localtime(first.measured_at).strftime("%Y-%m-%d %H:%M") == "2026-03-26 12:00"
    assert timezone.localtime(second.measured_at).strftime("%H:%M") == "07:15"
    assert first.weight_kg == 132.48 and first.fat_kg == 56.22 and first.muscle_kg == 37.7
    assert first.water_pct == 43.2
    assert first.source == WeighIn.Source.IMPORT


def test_reimport_changes_only_what_changed():
    import_weigh_ins(CSV)
    again = import_weigh_ins(CSV.replace("131.5732", "131.6"))
    assert (again.new, again.changed, again.unchanged) == (0, 1, 1)
    assert WeighIn.objects.count() == 2


def test_synced_or_typed_weigh_in_on_the_same_day_wins():
    WeighIn.objects.create(
        measured_at=timezone.make_aware(datetime(2026, 3, 26, 8, 0)),
        weight_kg=132.0,
        source=WeighIn.Source.DEVICE,
    )
    report = import_weigh_ins(CSV)
    assert (report.new, report.skipped) == (1, 1)
    assert "phone or scales weigh-in, which wins" in report.problems[0]
    assert WeighIn.objects.filter(source=WeighIn.Source.IMPORT).count() == 1


def test_bad_rows_are_reported_and_missing_columns_refused():
    report = import_weigh_ins("date,weight_kg\nyesterday,130\n2026-01-01,999\n2026-01-02,130\n")
    assert report.new == 1 and report.skipped == 2
    assert "Line 2" in report.problems[0] and "Line 3" in report.problems[1]
    with pytest.raises(ValueError):
        import_weigh_ins("day,kg\n2026-01-01,130\n")


def test_dry_run_changes_nothing():
    report = import_weigh_ins(CSV, dry_run=True)
    assert report.new == 2 and not WeighIn.objects.exists()


def test_command(tmp_path: Path, capsys):
    path = tmp_path / "w.csv"
    path.write_text(CSV)
    call_command("import_weigh_ins", str(path))
    assert WeighIn.objects.count() == 2


def test_import_page_preview_then_confirm(logged_in):
    url = reverse("weight:import")
    upload = SimpleUploadedFile("w.csv", CSV.encode(), content_type="text/csv")
    page = logged_in.post(url, {"csv_file": upload})
    body = page.content.decode()
    assert "Ready to import" in body and "26 Mar 26" in body and "43.2" in body
    assert not WeighIn.objects.exists()
    done = logged_in.post(url, {"action": "confirm"})
    assert done.status_code == 302
    assert WeighIn.objects.count() == 2


def test_settings_links_the_weigh_in_import(logged_in):
    assert (
        reverse("weight:import")
        in logged_in.get(reverse("settings_section", args=["import"])).content.decode()
    )
