"""A plain agenda for now (0.7.1): the next four weeks, a day per row. The real Calendar
page comes in 0.7.4 from the mock Ben picks."""

from __future__ import annotations

from datetime import date, timedelta

from django.conf import settings
from django.contrib import messages
from django.db.models import Count
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_GET, require_POST

from dagda import days
from trackers.calendar import feeds, services, sync
from trackers.calendar.models import Calendar, Event

SPAN = 28


@require_GET
def agenda(request):
    today = days.today()
    try:
        first = date.fromisoformat(request.GET.get("d", ""))
    except ValueError:
        first = today
    last = first + timedelta(days=SPAN - 1)
    by_day: dict[date, list] = {}
    for e in services.between(first, last):
        day = max(e.first_day, first)
        while day <= min(e.last_day, last):
            by_day.setdefault(day, []).append(e)
            day += timedelta(days=1)
    rows = [
        {
            "day": d,
            "today": d == today,
            "events": sorted(es, key=lambda e: (not e.all_day, e.start)),
        }
        for d, es in sorted(by_day.items())
    ]
    url = reverse("calendar:agenda")
    return render(
        request,
        "calendar/agenda.html",
        {
            "rows": rows,
            "first": first,
            "last": last,
            "earlier": f"{url}?d={(first - timedelta(days=SPAN)).isoformat()}",
            "later": f"{url}?d={(last + timedelta(days=1)).isoformat()}",
            "now_url": url if first != today else "",
        },
    )


def _back():
    return redirect(reverse("settings") + "#st-calendar")


@require_POST
def feed_add(request):
    name = request.POST.get("name", "").strip()[:80]
    url = request.POST.get("url", "").strip()[:500]
    if not name or not url.startswith(("http://", "https://", "webcal://")):
        messages.error(request, "A calendar needs a name and an http(s) or webcal link.")
        return _back()
    cal = Calendar.objects.create(name=name, feed_url=url, writable=False)
    count = feeds.refresh(cal)
    cal.refresh_from_db()
    if cal.last_error:
        messages.error(request, f"Added {name}, but it couldn't be read: {cal.last_error}")
    else:
        messages.success(request, f"Added {name}: {count} events.")
    return _back()


@require_POST
def feed_toggle(request, pk: int):
    cal = get_object_or_404(Calendar, pk=pk, is_default=False)
    cal.shown = not cal.shown
    cal.save(update_fields=["shown"])
    return _back()


@require_POST
def feed_delete(request, pk: int):
    get_object_or_404(Calendar, pk=pk, is_default=False).delete()
    return _back()


@require_POST
def sync_now(request):
    if Calendar.objects.exclude(feed_url="").exists():
        feeds.refresh_all()
    if not sync.enabled():
        messages.success(request, "Read-only calendars refreshed.")
        return _back()
    result = sync.run()
    if result["ok"]:
        messages.success(
            request,
            f"Calendar synced: sent {result['pushed']}, took in {result['pulled']}.",
        )
    else:
        messages.error(request, f"Calendar sync failed: {result['error']}")
    return _back()


def settings_context() -> dict:
    """Settings > Calendar sync."""
    home = Calendar.objects.filter(is_default=True).first()
    return {
        "enabled": sync.enabled(),
        "url": settings.CALDAV_URL,
        "synced": home.last_synced_at if home else None,
        "error": home.last_error if home else "",
        "failing_since": home.failing_since if home else None,
        "waiting": Event.objects.filter(dirty=True, calendar__is_default=True).count()
        if sync.enabled()
        else 0,
        "feeds": list(Calendar.objects.exclude(feed_url="").annotate(n=Count("events"))),
    }
