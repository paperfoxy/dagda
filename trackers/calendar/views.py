"""A plain agenda for now (0.7.1): the next four weeks, a day per row. The real Calendar
page comes in 0.7.4 from the mock Ben picks."""

from __future__ import annotations

from datetime import date, timedelta

from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.http import require_GET

from dagda import days
from trackers.calendar import services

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
