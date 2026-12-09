"""The Calendar page (the week grid Ben picked, 7 Dec), an event's own page with its edit
form and flip delete, other calendars and Sync now in Settings."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from urllib.parse import parse_qsl, urlencode, urlsplit

from django import forms
from django.conf import settings
from django.contrib import messages
from django.db.models import Count, Q
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_GET, require_POST

from trackers.calendar import categories, feeds, page, repeats, services, sync
from trackers.calendar.models import Calendar, Category, Event, Holiday


@require_GET
def agenda(request):
    return render(request, "calendar/page.html", page.context(request))


def week_url(day: date) -> str:
    return f"{reverse('calendar:agenda')}?week={day.isoformat()}"


def _return_to(request, day: date) -> str:
    """Where a save or delete from the calendar page goes: the same view (month or week, the
    same dates, What I did / 24h as they were) the drawer was opened over (Ben, 9 Dec). From
    anywhere else, the week the event is in."""
    ref = request.META.get("HTTP_REFERER", "")
    if ref and url_has_allowed_host_and_scheme(
        ref, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    ):
        u = urlsplit(ref)
        if u.path == reverse("calendar:agenda"):
            q = [
                (k, v)
                for k, v in parse_qsl(u.query, keep_blank_values=True)
                if k not in ("drawer", "event")
            ]
            return u.path + (f"?{urlencode(q)}" if q else "")
    return week_url(day)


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
            # a gym event is ticked off by a workout logged that day
            "gym": services.gym_day(shown.first_day) if e.is_gym else None,
            "back": week_url(shown.first_day),
            "on": request.GET.get("on", ""),
        },
    )


class EventForm(forms.Form):
    title = forms.CharField(max_length=200)
    # the categories are ticked keys (read from the post as a list); new ones typed here
    new_category = forms.CharField(max_length=200, required=False)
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
    was_start, was_end = timezone.localtime(e.start), timezone.localtime(e.end)
    if data["all_day"]:
        e.start = services.midnight(day)
        e.end = services.midnight(data["last_date"] + timedelta(days=1))
    else:
        e.start = datetime.combine(day, data["start"], tz)
        end_day = day
        if not e.all_day and data["end"] == was_end.time().replace(second=0, microsecond=0):
            # end time untouched: keep how many days it runs over, so Fri 22:00 to Sun
            # 02:00 stays that way (the form only has one date for timed events; review 5)
            end_day = day + (was_end.date() - was_start.date())
        e.end = datetime.combine(end_day, data["end"], tz)
        if e.end <= e.start:
            e.end += timedelta(days=1)  # 22:00 to 01:00 runs past midnight
    e.all_day = data["all_day"]
    e.title = data["title"].strip()
    e.location = data["location"].strip()
    e.notes = data["notes"].strip()
    e.dirty = True


def _picked(e: Event, post) -> list[Category]:
    """The keys ticked plus any typed in (several, Ben 8 Dec); the main one stays main
    while it's still ticked."""
    names = [n for n in post.getlist("category") if n.strip()]
    names += categories.split(post.get("new_category", ""))
    cats: list[Category] = []
    for n in names:
        c = categories.get_or_make(n)[0]
        if c not in cats:
            cats.append(c)
    if e.category_id and e.category in cats:
        cats.remove(e.category)
        cats.insert(0, e.category)
    return cats


def event_edit(request, pk: int):
    e = _live(pk)
    if not e.calendar.writable:
        raise Http404("Read-only calendar")
    form = EventForm(request.POST or None, initial=EventForm.initial_for(e))
    drawer = bool(request.GET.get("drawer"))
    if request.method == "POST" and form.is_valid():
        _apply(e, form.cleaned_data)
        e.save()
        had = e.category_id
        cats = _picked(e, request.POST)
        categories.set_on(e, cats)
        # unticking every key is a choice to leave it; never having picked one isn't
        left = not cats and (bool(had) or e.category_left)
        Event.objects.filter(pk=e.pk).update(category_left=left)
        sync.push_quietly(e)
        messages.success(request, f"Saved {e.title}.")
        if drawer:  # back to the view it was opened over, the drawer shut
            return redirect(_return_to(request, e.first_day))
        return redirect("calendar:event", pk=e.pk)
    return render(
        request,
        "calendar/_drawer.html" if drawer else "calendar/event_edit.html",
        {
            "e": e,
            "form": form,
            "categories": Category.objects.all(),
            "checked": (
                {n.casefold() for n in request.POST.getlist("category")}
                if request.method == "POST"
                else {c.name.casefold() for c in e.cats}
            ),
            "editing": True,
            "side_keys": not drawer,  # the page has Save in its side third (Ben, 8 Dec)
            "saved": [] if drawer else _saved_event(e),
        },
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
    return redirect(_return_to(request, e.first_day))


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
def feed_category(request, pk: int):
    """A read-only calendar's default category (Q2, review 5): what its uncategorised
    events are filed under. Blank clears it."""
    cal = get_object_or_404(Calendar, pk=pk, is_default=False)
    names = categories.split(request.POST.get("category", ""))
    cal.default_category = categories.get_or_make(names[0])[0] if names else None
    cal.save(update_fields=["default_category"])
    n = feeds.file_under_default(cal)
    if cal.default_category:
        messages.success(
            request, f"{cal.name}: filed under {cal.default_category.name} ({n} events sorted)."
        )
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
        "feeds": list(
            Calendar.objects.exclude(feed_url="")
            .select_related("default_category")
            .annotate(n=Count("events"))
        ),
        "categories": list(Category.objects.order_by("name")),
    }


def category_list(request):
    """Settings > Calendar > Category colours (Ben, 8 Dec): every category with its
    colour on a slider, a live sticker, and whether it counts as gym. Names can be
    changed here too; brigit only ever makes new ones from the person's words."""
    cats = list(categories.with_uses().order_by("name"))
    if request.method == "POST":
        taken = {c.name.casefold(): c.pk for c in cats}
        changed = 0
        renamed: list[int] = []
        for c in cats:
            name = " ".join(request.POST.get(f"name-{c.pk}", c.name).split())[:40] or c.name
            if taken.get(name.casefold(), c.pk) != c.pk:
                messages.error(request, f"There's already a category called {name}.")
                name = c.name
            try:
                hue = int(request.POST.get(f"hue-{c.pk}", c.hue)) % 360
            except ValueError:
                hue = c.hue
            gym = request.POST.get(f"gym-{c.pk}") == "on"
            if (name, hue, gym) != (c.name, c.hue, c.is_gym):
                if name != c.name:  # the phone must get the new name too (review 5)
                    renamed.append(c.pk)
                taken.pop(c.name.casefold(), None)
                taken[name.casefold()] = c.pk
                c.name, c.hue, c.is_gym = name, hue, gym
                c.save(update_fields=["name", "hue", "is_gym"])
                changed += 1
        # Q3 (review 5): "fold into" another category, or delete
        folded = 0
        for c in cats:
            fate = request.POST.get(f"fate-{c.pk}", "")
            if fate == "delete":
                categories.delete(c)
                folded += 1
            elif fate.isdigit() and int(fate) != c.pk:
                into = Category.objects.filter(pk=int(fate)).first()
                if into is not None:
                    categories.merge(c, into)
                    folded += 1
        if folded:
            messages.success(
                request, f"{folded} categor{'y' if folded == 1 else 'ies'} merged or deleted."
            )
        if renamed:
            Event.objects.filter(
                Q(category__in=renamed) | Q(also__in=renamed), calendar__is_default=True
            ).update(dirty=True)
            sync.flush_quietly()
        if changed:
            messages.success(request, f"Saved {changed} categor{'y' if changed == 1 else 'ies'}.")
        return redirect("calendar:categories")
    return render(request, "calendar/categories.html", {"cats": cats})


@require_POST
def category_add(request):
    """The edit form's + key (Ben, 8 Dec): make the typed categories now, each with its own
    colour, and send back their keys already latched, to drop into the key bank."""
    from django.http import HttpResponse
    from django.template.loader import render_to_string

    made = [categories.get_or_make(n)[0] for n in categories.split(request.POST.get("name", ""))]
    return HttpResponse(
        "".join(
            render_to_string("calendar/_catkey.html", {"c": c, "on": True, "inline": True})
            for c in made
        )
    )


def _saved_event(e: Event) -> list[tuple[str, str]]:
    """The edit page's side third: the event as it is saved now (Ben, 8 Dec)."""
    start, end = timezone.localtime(e.start), timezone.localtime(e.end)
    if e.all_day:
        when = f"{e.first_day:%a %-d %b}" + (
            f" to {e.last_day:%a %-d %b}" if e.last_day != e.first_day else ""
        )
    else:
        when = f"{start:%a %-d %b %H:%M}–{end:%H:%M}"
    rows = [("title", e.title), ("when", when)]
    if e.location:
        rows.append(("where", e.location))
    rows.append(("categories", ", ".join(c.name for c in e.cats) or "Uncategorised"))
    if e.rrule:
        rows.append(("repeats", "yes"))
    return rows
