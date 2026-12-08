"""The Calendar page (Phase 7, Ben picked the week grid on 7 Dec): a week drum, then hours
down and days across with kind-coloured blocks, a faint overlay of what was logged (a key
turns it off) and a now line. Phones get the week as day rows. Side third: today, next up,
gym days this week, sync."""

from __future__ import annotations

from datetime import date, datetime, timedelta

from django.urls import reverse
from django.utils import timezone

from dagda import days
from trackers.activity import page as out_page
from trackers.calendar import services, sync
from trackers.calendar.models import Calendar

GRID_FROM, GRID_TO = 7, 23  # hours shown on the week grid, widened to fit events


def _did(first: date, last: date) -> dict[date, list[dict]]:
    """Logged workouts and Out and about, for the faint overlay (Ben: toggleable)."""
    from trackers.activity.models import Activity
    from trackers.exercise.models import Workout

    start, end = services.midnight(first), services.midnight(last + timedelta(days=1))
    out: dict[date, list[dict]] = {}
    for w in Workout.objects.filter(started_at__gte=start, started_at__lt=end):
        s = timezone.localtime(w.started_at)
        out.setdefault(s.date(), []).append(
            {
                "title": w.name or "Gym",
                "start": s,
                "minutes": (w.duration_seconds or 3600) // 60,
                "icon": "barbell",
            }
        )
    for a in Activity.objects.filter(started_at__gte=start, started_at__lt=end):
        s = timezone.localtime(a.started_at)
        out.setdefault(s.date(), []).append(
            {
                "title": a.kind.capitalize(),
                "start": s,
                "minutes": (a.duration_s or 1800) // 60,
                "icon": "person-simple-walk",
            }
        )
    return out


def _strip(week: date, this_week: date) -> list[dict]:
    out = []
    for i in range(-3, 4):
        start = week + timedelta(weeks=i)
        out.append(
            {
                "start": start,
                "end": start + timedelta(days=6),
                "num": start.isocalendar()[1],
                "selected": i == 0,
                "today": start == this_week,
                "filled": True,
                "url": f"{reverse('calendar:agenda')}?week={start.isoformat()}",
            }
        )
    return out


def _grid(
    week: date, events, did, today: date, now: datetime, show_did: bool, off: set[date]
) -> dict:
    lo, hi = GRID_FROM, GRID_TO
    for e in events:
        if not e.all_day:
            lo = min(lo, timezone.localtime(e.start).hour)
            hi = max(
                hi, timezone.localtime(e.end).hour + (1 if timezone.localtime(e.end).minute else 0)
            )
    hi = min(hi, 24)
    span = (hi - lo) * 60
    cols = []
    for i in range(7):
        d = week + timedelta(days=i)
        blocks, allday = [], []
        for e in events:
            if e.all_day:
                if e.first_day <= d <= e.last_day:
                    allday.append(e)
                continue
            s, f = timezone.localtime(e.start), timezone.localtime(e.end)
            if s.date() != d:
                continue
            top = ((s.hour - lo) * 60 + s.minute) / span * 100
            height = max(e.minutes, 55) / span * 100  # a sticker needs room for its words
            blocks.append(
                {
                    "e": e,
                    "top": round(top, 2),
                    "height": round(height, 2),
                    "time": f"{s:%H:%M}",
                    "tilt": _tilt(e.pk, d) // 3,
                    "end": f"{f:%H:%M}",
                }
            )
        ghosts = []
        if show_did:
            for g in did.get(d, []):
                top = ((g["start"].hour - lo) * 60 + g["start"].minute) / span * 100
                ghosts.append(
                    {
                        **g,
                        "top": round(max(top, 0), 2),
                        "height": round(g["minutes"] / span * 100, 2),
                    }
                )
        now_y = None
        if d == today and lo <= now.hour < hi:
            now_y = round(((now.hour - lo) * 60 + now.minute) / span * 100, 2)
        cols.append(
            {
                "day": d,
                "today": d == today,
                "holiday": d in off,
                "weekend": d.weekday() >= 5,
                "blocks": blocks,
                "allday": allday,
                "ghosts": ghosts,
                "now_y": now_y,
            }
        )
    hours = [{"h": h, "y": round((h - lo) * 60 / span * 100, 2)} for h in range(lo, hi)]
    return {"cols": cols, "hours": hours, "any_allday": any(c["allday"] for c in cols)}


def _away(day: date, today: date) -> str:
    n = (day - today).days
    return {0: "today", 1: "tomorrow"}.get(n, f"in {n} days")


def _gym_state(planned: bool, done: bool, day: date, today: date) -> str:
    """ "done" (a workout was logged), "planned" (still to come), "missed" (planned, the day
    has gone with no workout), or "" (no gym that day)."""
    if done:
        return "done"
    if not planned:
        return ""
    return "missed" if day < today else "planned"


def _side(today: date, now: datetime, week: date, off: set[date], did: dict) -> dict:
    """The side third (Ben, 7 Dec): next up as the drawer's two readouts, then the week at a
    glance (kind dots, busy hours, a gym icon that is planned, done or missed), then sync."""
    last = week + timedelta(days=6)
    coming = [e for e in services.between(today, today + timedelta(days=60)) if e.start > now]
    nxt = next((e for e in coming if e.kind != "gym"), None)
    week_events = services.between(week, last)
    gym_planned = [e for e in week_events if e.kind == "gym"]
    gym_days = {e.first_day for e in gym_planned}
    done_days = {d for d, items in did.items() if any(g["icon"] == "barbell" for g in items)}
    glance = []
    for i in range(7):
        d = week + timedelta(days=i)
        es = [e for e in week_events if e.first_day <= d <= e.last_day]
        busy = sum(e.minutes for e in es if not e.all_day)
        glance.append(
            {
                "day": d,
                "events": es,
                "busy_h": round(busy / 60, 1),
                "busy_pct": min(100, round(busy / (16 * 60) * 100)),
                "holiday": d in off,
                "today": d == today,
                "gym": _gym_state(d in gym_days, d in done_days, d, today),
            }
        )
    home = Calendar.objects.filter(is_default=True).first()
    return {
        "next": nxt,
        "next_in": (nxt.first_day - today).days if nxt else None,
        "next_away": _away(nxt.first_day, today) if nxt else "",
        "glance": glance,
        "sync_on": sync.enabled(),
        "synced": home.last_synced_at if home else None,
        "sync_error": home.last_error if home else "",
        "feeds": Calendar.objects.exclude(feed_url="").filter(shown=True),
    }


def _month_strip(first: date, today: date) -> list[dict]:
    out = []
    for i in range(-3, 4):
        y, m = divmod(first.month - 1 + i, 12)
        start = date(first.year + y, m + 1, 1)
        out.append(
            {
                "date": start,
                "selected": i == 0,
                "today": (start.year, start.month) == (today.year, today.month),
                "filled": True,
                "url": f"{reverse('calendar:agenda')}?month={start:%Y-%m}",
            }
        )
    return out


def _tilt(pk: int, day: date) -> int:
    """A sticker's slant in tenths of a degree, the same every time it's drawn."""
    return ((pk * 37 + day.toordinal() * 11) % 61) - 30


def _order(pk: int, day: date) -> int:
    """When a sticker goes on, 0-29: scattered over the month, not left to right (Ben, 8 Dec)."""
    return (pk * 53 + day.toordinal() * 29) % 30


def _month(first: date, today: date) -> dict:
    """The month view (Ben, 7 Dec: like his wall calendar): a row per weekday, Monday first,
    a column per week; events go on as sticky notes."""
    start = first - timedelta(days=first.weekday())
    y, m = divmod(first.month, 12)
    next_first = date(first.year + y, m + 1, 1)
    end = next_first + timedelta(days=(6 - (next_first - timedelta(days=1)).weekday()) - 1)
    events = services.between(start, end)
    off = services.holidays(start, end)
    did = _did(start, end)
    done_days = {d for d, items in did.items() if any(g["icon"] == "barbell" for g in items)}
    weeks, d = [], start
    while d <= end:
        row = []
        for _ in range(7):
            es = sorted(
                (e for e in events if e.first_day <= d <= e.last_day),
                key=lambda e: (not e.all_day, e.start),
            )
            gym_e = next((e for e in es if e.kind == "gym"), None)
            gym = gym_e is not None
            notes = [e for e in es if e.kind != "gym"]  # gym is its own small barbell sticker
            busy = sum(e.minutes for e in es if not e.all_day)
            row.append(
                {
                    "day": d,
                    "in": d.month == first.month,
                    "today": d == today,
                    "holiday": d in off,
                    "weekend": d.weekday() >= 5,
                    "events": es,
                    "shown": [
                        {"e": e, "tilt": _tilt(e.pk, d), "order": _order(e.pk, d)}
                        for e in notes[:4]
                    ],
                    "more": max(0, len(notes) - 4),
                    "gym": _gym_state(gym, d in done_days, d, today),
                    "gym_e": gym_e,
                    "gym_tilt": _tilt(gym_e.pk if gym_e else 7, d) * 4,
                    # loose placement (Ben, 7 Dec): a % spot in the box, near the middle when alone
                    "gym_order": _order(gym_e.pk if gym_e else 3, d),
                    "gym_dx": (d.toordinal() * 37) % 41,
                    "gym_dy": (d.toordinal() * 23) % 31,
                    # the lit LCD behind it lines up a few px off (Ben, 7 Dec)
                    "gym_mx": ((d.toordinal() * 13) % 5 - 2) / 2,
                    "gym_my": ((d.toordinal() * 17) % 5 - 2) / 2,
                    "busy_pct": min(100, round(busy / (12 * 60) * 100)),
                    "week_url": f"{reverse('calendar:agenda')}?week={d.isoformat()}",
                }
            )
            d += timedelta(days=1)
        weeks.append(row)
    rows = [[week[i] for week in weeks] for i in range(7)]
    return {"first": first, "weeks": weeks, "rows": rows}


def context(request) -> dict:
    show_did = request.GET.get("did") == "1"  # off unless asked for (Ben, 7 Dec)
    today = days.today()
    now = timezone.localtime()
    this_week = out_page.week_start(today)
    week = out_page.parse_week(request.GET.get("week", ""), today)
    last = week + timedelta(days=6)
    events = services.between(week, last)
    did = _did(week, last)
    off = services.holidays(week, last)
    ctx = {
        "show_did": show_did,
        "today": today,
        "week": week,
        "week_end": last,
        "strip": _strip(week, this_week),
        "did_toggle": f"{reverse('calendar:agenda')}?week={week.isoformat()}"
        f"&did={'0' if show_did else '1'}",
        "side": _side(today, now, week, off, did),
        "grid": _grid(week, events, did, today, now, show_did, off),
        "phone_rows": _rows(week, last, events, did, today, show_did, off),
        "open_event": request.GET.get("event", "")
        if request.GET.get("event", "").isdigit()
        else "",
        "view": "week",
    }
    month = request.GET.get("month", "")
    if month:
        try:
            first = date.fromisoformat(f"{month}-01")
        except ValueError:
            first = today.replace(day=1)
        ctx.update(
            view="month",
            month=_month(first, today),
            month_strip=_month_strip(first, today),
        )
    ctx["week_url"] = f"{reverse('calendar:agenda')}?week={week.isoformat()}"
    ctx["month_url"] = f"{reverse('calendar:agenda')}?month={week:%Y-%m}"
    return ctx


def _rows(first, last, events, did, today, show_did, off) -> list[dict]:
    rows = []
    d = first
    while d <= last:
        es = [e for e in events if e.first_day <= d <= e.last_day]
        es.sort(key=lambda e: (not e.all_day, e.start))
        gs = did.get(d, []) if show_did else []
        if es or gs or d == today:
            rows.append(
                {
                    "day": d,
                    "today": d == today,
                    "events": es,
                    "did": gs,
                    "weekend": d.weekday() >= 5,
                    "holiday": d in off,
                }
            )
        d += timedelta(days=1)
    return rows
