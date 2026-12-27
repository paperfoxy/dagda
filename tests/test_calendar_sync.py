"""Calendar CalDAV sync (Phase 7, 0.7.2), against a real Radicale started for the run."""

import socket
import subprocess
import sys
import time
from datetime import datetime

import caldav
import pytest
from caldav.elements.dav import DisplayName
from django.core.management import call_command
from django.urls import reverse
from django.utils import timezone

from agent.contract import ToolContext
from journal.models import Alert, Entry
from trackers.calendar import sync
from trackers.calendar.models import Calendar, Event, PendingDelete
from trackers.calendar.tracker import CalendarTracker, _sync_failing

pytestmark = pytest.mark.django_db

NOW = datetime(2026, 12, 7, 10, 0)  # Monday


@pytest.fixture(scope="module")
def radicale(tmp_path_factory):
    folder = tmp_path_factory.mktemp("radicale")
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    config = folder / "config"
    config.write_text(
        f"[server]\nhosts = 127.0.0.1:{port}\n[auth]\ntype = none\n"
        f"[storage]\nfilesystem_folder = {folder / 'data'}\n[rights]\ntype = authenticated\n"
        "[logging]\nlevel = warning\n"
    )
    proc = subprocess.Popen(
        [sys.executable, "-m", "radicale", "--config", str(config)],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    for _ in range(100):
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.1).close()
            break
        except OSError:
            time.sleep(0.1)
    yield f"http://127.0.0.1:{port}/"
    proc.terminate()
    proc.wait()


@pytest.fixture
def server(radicale, settings, request):
    """A fresh calendar on the server for each test, set as Dagda's."""
    dav = caldav.DAVClient(radicale, username="ben", password="x", require_tls=False)
    name = f"t{abs(hash(request.node.name)) % 10**8}"
    cal = dav.principal().make_calendar(name=name, cal_id=name)
    settings.CALDAV_URL = str(cal.url)
    settings.CALDAV_USERNAME = "ben"
    settings.CALDAV_PASSWORD = "x"
    yield cal
    cal.delete()


def _ctx(text):
    entry = Entry.objects.create(text=text)
    Entry.objects.filter(pk=entry.pk).update(created_at=timezone.make_aware(NOW))
    entry.refresh_from_db()
    return ToolContext(now=timezone.make_aware(NOW), entry=entry)


def _run(name, ctx, **arguments):
    tool = next(t for t in CalendarTracker().tools() if t.name == name)
    return tool.handler(ctx, tool.args.model_validate(arguments))


def _on_server(cal):
    return {e.icalendar_component["SUMMARY"]: e for e in cal.events()}


def _phone_event(cal, uid, summary, start="20261209T090000Z", end="20261209T100000Z", extra=""):
    start = start if start.startswith(";") else f":{start}"
    end = end if end.startswith(";") else f":{end}"
    return cal.save_event(
        "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//phone//EN\r\nBEGIN:VEVENT\r\n"
        f"UID:{uid}\r\nDTSTAMP:20261207T100000Z\r\nDTSTART{start}\r\nDTEND{end}\r\n"
        f"SUMMARY:{summary}\r\n{extra}END:VEVENT\r\nEND:VCALENDAR\r\n"
    )


def test_a_typed_event_reaches_the_server(server):
    result = _run(
        "add_event",
        _ctx("dentist tuesday 3pm"),
        title="Dentist",
        date="tuesday",
        start_time="15:00",
        location="Smile Dental",
    )
    assert result.ok, result.message
    e = Event.objects.get()
    assert not e.dirty and e.href and e.etag
    remote = _on_server(server)["Dentist"].icalendar_component
    assert remote["LOCATION"] == "Smile Dental"
    assert remote.decoded("DTSTART") == e.start
    assert "CATEGORIES" not in remote  # brigit asks which category first (Ben, 8 Dec)
    from trackers.calendar.categories import get_or_make

    e.category = get_or_make("Health")[0]
    e.dirty = True
    e.save()
    sync.push(e)
    remote = _on_server(server)["Dentist"].icalendar_component
    assert "Health" in remote["CATEGORIES"].to_ical().decode()


def test_phone_events_come_in_and_their_changes_and_deletes_follow(server):
    _phone_event(server, "p1", "Dinner at Sam's")
    _phone_event(server, "p2", "Birthday", start=";VALUE=DATE:20261211", end=";VALUE=DATE:20261212")
    assert sync.run()["ok"]
    dinner = Event.objects.get(title="Dinner at Sam's")
    assert dinner.source == "phone" and not dinner.dirty
    birthday = Event.objects.get(title="Birthday")
    assert birthday.all_day and birthday.first_day.isoformat() == "2026-12-11"

    _phone_event(server, "p1", "Dinner at Sam's", start="20261209T190000Z", end="20261209T210000Z")
    server.event_by_uid("p2").delete()
    assert sync.run()["ok"]
    dinner.refresh_from_db()
    birthday.refresh_from_db()
    assert timezone.localtime(dinner.start).hour == 19
    assert birthday.cancelled_at is not None


def test_cancel_and_undo_follow_to_the_server(server):
    add = _ctx("dentist tuesday 3pm")
    _run("add_event", add, title="Dentist", date="tuesday", start_time="15:00")
    e = Event.objects.get()
    cancel = _ctx("cancel the dentist")
    assert _run("cancel_event", cancel, event_id=e.pk).ok
    assert "Dentist" not in _on_server(server)
    from trackers.calendar import services

    services.undo_entry(cancel.entry)  # the cancel undone: it goes back to the phone
    assert "Dentist" in _on_server(server)
    services.undo_entry(add.entry)  # the add undone: it goes from the phone
    assert "Dentist" not in _on_server(server)
    assert not PendingDelete.objects.exists()


def test_both_sides_changed_keeps_the_phones_version(server):
    _run(
        "add_event",
        _ctx("dentist tuesday 3pm"),
        title="Dentist",
        date="tuesday",
        start_time="15:00",
    )
    e = Event.objects.get()
    remote = server.event_by_uid(e.uid)
    remote.icalendar_component["SUMMARY"] = "Dentist (moved by phone)"
    remote.save()
    Event.objects.filter(pk=e.pk).update(location="Here", dirty=True)  # an unsent change
    assert sync.run()["ok"]
    e.refresh_from_db()
    assert e.title == "Dentist (moved by phone)" and not e.dirty
    assert Alert.objects.filter(kind="calendar.conflict").exists()


def test_alarms_set_on_the_phone_survive_an_edit_here(server):
    alarm = "BEGIN:VALARM\r\nACTION:DISPLAY\r\nTRIGGER:-PT1H\r\nDESCRIPTION:x\r\nEND:VALARM\r\n"
    _phone_event(server, "p3", "Haircut", extra=alarm)
    sync.run()
    e = Event.objects.get()
    assert _run(
        "update_event",
        _ctx("haircut is at the barber on the corner"),
        event_id=e.pk,
        location="Barber on the corner",
    ).ok
    remote = server.event_by_uid("p3")
    assert "VALARM" in remote.data and "Barber on the corner" in remote.data


def test_a_server_that_cant_be_reached(settings):
    settings.CALDAV_URL = "http://127.0.0.1:9/dagda/"
    result = _run(
        "add_event",
        _ctx("dentist tuesday 3pm"),
        title="Dentist",
        date="tuesday",
        start_time="15:00",
    )
    assert result.ok  # saved here; sent later
    assert Event.objects.get().dirty
    assert not sync.run()["ok"]
    home = Calendar.default()
    assert home.failing_since and home.last_error
    later = home.failing_since + timezone.timedelta(minutes=31)
    assert _sync_failing(later, {"minutes": 30})
    assert not _sync_failing(home.failing_since, {"minutes": 30})


def test_calendar_check_and_sync_now(server, logged_in):
    call_command("calendar_check", "--sync")
    page = logged_in.get(reverse("settings_section", args=["calendar"])).content.decode()
    assert "Last sync" in page and "Sync now" in page
    response = logged_in.post(reverse("calendar:sync_now"))
    assert response.status_code == 302
    assert Calendar.default().last_synced_at is not None


def test_nothing_syncs_without_a_server(settings):
    settings.CALDAV_URL = ""
    assert _run(
        "add_event",
        _ctx("dentist tuesday 3pm"),
        title="Dentist",
        date="tuesday",
        start_time="15:00",
    ).ok
    assert Event.objects.get().dirty and not sync.run()["ok"]


def test_calendar_check_can_make_the_calendar(radicale, settings):
    settings.CALDAV_URL = f"{radicale}ben/made-by-check/"
    settings.CALDAV_USERNAME = "ben"
    call_command("calendar_check", "--create")
    dav = caldav.DAVClient(radicale, username="ben", password="x", require_tls=False)
    names = [c.get_display_name() for c in dav.principal().calendars()]
    assert "Made by check" in names  # named from the URL


@pytest.mark.parametrize(
    "url, name, expected",
    [
        ("http://docker.lan:5232/ben/dagda/", "", "Dagda"),
        ("http://docker.lan:5232/ben/life/", "", "Life"),
        ("http://docker.lan:5232/ben/My%20Plans", "", "My Plans"),
        ("http://docker.lan:5232/ben/my-plans/", "", "My plans"),
        ("http://docker.lan:5232/ben/-gym--and-work-/", "", "Gym and work"),
        ("http://docker.lan:5232/ben/0b7c2e8e-6a1f-4c55-9a7e-2d3b9c1f00aa/", "", "Dagda"),
        ("", "", "Dagda"),
        ("http://docker.lan:5232/ben/life/", "  Ben's diary ", "Ben's diary"),
    ],
)
def test_the_calendar_name_comes_from_env(settings, url, name, expected):
    settings.CALDAV_URL, settings.CALDAV_CALENDAR_NAME = url, name
    assert Calendar.default().name == expected


def _name_on(cal):
    return cal.get_property(DisplayName(), use_cached=False)


def test_a_changed_name_follows_to_dagda_and_the_server(server, settings):
    assert sync.run()["ok"]  # named from the URL, capital first letter
    assert (
        _name_on(server) == Calendar.default().name == server.url.path.split("/")[-2].capitalize()
    )
    settings.CALDAV_CALENDAR_NAME = "Plans & things"
    assert sync.run()["ok"]
    assert Calendar.default().name == "Plans & things"
    assert _name_on(server) == "Plans & things"
    call_command("calendar_check")  # already right: nothing to rename
    assert _name_on(server) == "Plans & things"


def test_a_failed_pull_keeps_what_was_pushed(server, monkeypatch):
    """Review 5: pushes are saved as they land, so a pull that fails afterwards doesn't
    make the next round see its own push as a phone change (a false conflict)."""
    Event.objects.create(
        calendar=Calendar.default(),
        title="Dentist",
        start=timezone.make_aware(datetime(2026, 12, 9, 15)),
        end=timezone.make_aware(datetime(2026, 12, 9, 16)),
        dirty=True,
    )

    def broken(dav=None):
        raise RuntimeError("server went away")

    monkeypatch.setattr(sync, "pull", broken)
    assert not sync.run()["ok"]
    e = Event.objects.get()
    assert e.href and e.etag and not e.dirty
    monkeypatch.undo()
    assert sync.run()["ok"]
    assert not Alert.objects.filter(kind="calendar.conflict").exists()
