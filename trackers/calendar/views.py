"""The Calendar page (the week grid Ben picked, 7 Dec), an event's own page with its edit
form and flip delete, other calendars and Sync now in Settings."""

from __future__ import annotations

from datetime import date, datetime, timedelta

from django import forms
from django.conf import settings
from django.contrib import messages
from django.db.models import Count
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST

from trackers.calendar import feeds, page, repeats, services, sync
from trackers.calendar.models import Calendar, Event, Holiday


@require_GET
def agenda(request):
    return render(request, "calendar/page.html", page.context(request))


def week_url(day: date) -> str:
    return f"{reverse('calendar:agenda')}?week={day.isoformat()}"


def _live(pk: int) -> Event:
    return get_object_or_404(Event.objects.select_related("calendar"), pk=pk, cancelled_at=None)


def _shown(e: Event, on: str) -> Event:
    """The date asked for (?on=) of a series, else the event itself."""
    if not e.rrule:
        return e
    try:
        day = date.fromisoformat(on)
    except ValueError:
        day = None
    if day:
        found = repeats.occurrences(
            e, services.midnight(day), services.midnight(day + timedelta(days=1))
        )
        if found:
            return found[0]
    nxt = repeats.next_date(e, timezone.now() - timedelta(days=1))
    if nxt:
        found = repeats.occurrences(e, nxt, nxt + timedelta(minutes=1))
        if found:
            return found[0]
    return e


def _away(day: date) -> str:
    """ "today", "tomorrow", "in 3 days", "yesterday", "5 days ago" (calendar dates)."""
    n = (day - timezone.localdate()).days
    if n == 0:
        return "today"
    if n == 1:
        return "tomorrow"
    if n == -1:
        return "yesterday"
    return f"in {n} days" if n > 0 else f"{-n} days ago"


def _length(minutes: int) -> str:
    """ "30 min", "1 hour", "1 hour 15 min", "2 hours" """
    h, m = divmod(minutes, 60)
    hours = f"{h} hour{'s' if h != 1 else ''}" if h else ""
    return " ".join(x for x in (hours, f"{m} min" if m else "") if x) or "0 min"


@require_GET
def event_detail(request, pk: int):
    e = _live(pk)
    shown = _shown(e, request.GET.get("on", ""))
    read_only = not e.calendar.writable
    clashes = [] if shown.all_day else services.clashes(shown.start, shown.end, exclude=e.pk)
    return render(
        request,
        "calendar/_drawer.html" if request.GET.get("drawer") else "calendar/event.html",
        {
            "e": e,
            "shown": shown,
            "read_only": read_only,
            "repeat": repeats.describe_rule(e.rrule) if e.rrule else "",
            "away": _away(shown.first_day),
            "length": _length(shown.minutes),
            "clashes": clashes,
            "back": week_url(shown.first_day),
            "on": request.GET.get("on", ""),
        },
    )


class EventForm(forms.Form):
    title = forms.CharField(max_length=200)
    kind = forms.ChoiceField(choices=Event.Kind.choices)
    date = forms.DateField()
    all_day = forms.BooleanField(required=False)
    last_date = forms.DateField(required=False)
    start = forms.TimeField(required=False)
    end = forms.TimeField(required=False)
    location = forms.CharField(max_length=200, required=False)
    notes = forms.CharField(required=False, widget=forms.Textarea)

    def clean(self):
        data = super().clean()
        if self.errors:
            return data
        if data["all_day"]:
            last = data.get("last_date") or data["date"]
            if last < data["date"]:
                raise forms.ValidationError("The last day can't be before the first.")
            data["last_date"] = last
        elif not data.get("start") or not data.get("end"):
            raise forms.ValidationError("Give a start and end time, or make it all-day.")
        return data

    @classmethod
    def initial_for(cls, e: Event) -> dict:
        start, end = timezone.localtime(e.start), timezone.localtime(e.end)
        return {
            "title": e.title,
            "kind": e.kind,
            "date": e.first_day,
            "all_day": e.all_day,
            "last_date": e.last_day,
            "start": None if e.all_day else start.time().replace(second=0),
            "end": None if e.all_day else end.time().replace(second=0),
            "location": e.location,
            "notes": e.notes,
        }


def _apply(e: Event, data: dict) -> None:
    day = data["date"]
    if e.rrule and day != e.first_day:  # a monthly rule names its date: move it too
        e.rrule = repeats.moved_rule(e.rrule, day)
    tz = timezone.get_current_timezone()
    if data["all_day"]:
        e.start = services.midnight(day)
        e.end = services.midnight(data["last_date"] + timedelta(days=1))
    else:
        e.start = datetime.combine(day, data["start"], tz)
        e.end = datetime.combine(day, data["end"], tz)
        if e.end <= e.start:
            e.end += timedelta(days=1)  # 22:00 to 01:00 runs past midnight
    e.all_day = data["all_day"]
    e.title = data["title"].strip()
    e.kind = data["kind"]
    e.location = data["location"].strip()
    e.notes = data["notes"].strip()
    e.dirty = True


def event_edit(request, pk: int):
    e = _live(pk)
    if not e.calendar.writable:
        raise Http404("Read-only calendar")
    form = EventForm(request.POST or None, initial=EventForm.initial_for(e))
    drawer = bool(request.GET.get("drawer"))
    if request.method == "POST" and form.is_valid():
        _apply(e, form.cleaned_data)
        e.save()
        sync.push_quietly(e)
        messages.success(request, f"Saved {e.title}.")
        if drawer:  # back to the week it's now in, the drawer shut
            return redirect(week_url(e.first_day))
        return redirect("calendar:event", pk=e.pk)
    return render(
        request,
        "calendar/_drawer.html" if drawer else "calendar/event_edit.html",
        {"e": e, "form": form, "kinds": Event.Kind.choices, "editing": True},
    )


@require_POST
def event_delete(request, pk: int):
    e = _live(pk)
    if not e.calendar.writable:
        raise Http404("Read-only calendar")
    e.cancelled_at = timezone.now()
    e.dirty = True
    e.save(update_fields=["cancelled_at", "dirty", "updated_at"])
    sync.push_quietly(e)
    series = " and every date in its series" if e.rrule else ""
    messages.success(request, f"Deleted {e.title}{series}.")
    return redirect(week_url(e.first_day))


@require_POST
def holiday_toggle(request, day: str):
    """Mark a weekday as a holiday, or unmark it. Weekends always are one."""
    try:
        d = date.fromisoformat(day)
    except ValueError as exc:
        raise Http404("Not a date") from exc
    if d.weekday() < 5:
        found = Holiday.objects.filter(day=d).first()
        if found and not found.cleared_at:
            found.delete()
        elif found:  # brigit unmarked it: mark it again
            found.cleared_at = None
            found.cleared_by_entry = found.cleared_by_job = None
            found.save()
        else:
            Holiday.objects.create(day=d)
    url = week_url(d)
    if request.POST.get("did") == "1":
        url += "&did=1"
    if request.POST.get("full") == "1":
        url += "&full=1"
    return redirect(url)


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
