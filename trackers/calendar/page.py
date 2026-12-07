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
            height = max(e.minutes, 20) / span * 100
            blocks.append(
                {
                    "e": e,
                    "top": round(top, 2),
                    "height": round(height, 2),
                    "time": f"{s:%H:%M}",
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


def _side(today: date, now: datetime, week: date, off: set[date], did: dict) -> dict:
    """MOCK (7 Dec): the side third two ways, ?side=a readouts | ?side=b week at a glance."""
    last = week + timedelta(days=6)
    todays = services.between(today, today)
    coming = [e for e in services.between(today, today + timedelta(days=60)) if e.start > now]
    nxt = next((e for e in coming if e.kind != "gym"), None)
    week_events = services.between(week, last)
    gym_planned = [e for e in week_events if e.kind == "gym"]
    gym_days = {e.first_day for e in gym_planned}
    done_days = {d for d, items in did.items() if any(g["icon"] == "barbell" for g in items)}
    lamps = []
    for i in range(7):
        d = week + timedelta(days=i)
        lamps.append(
            {
                "day": d,
                "planned": d in gym_days,
                "done": d in done_days,
                "past": d < today,
                "today": d == today,
                "holiday": d in off,
            }
        )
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
                "gym": d in gym_days,
            }
        )
    from trackers.calendar.models import Holiday

    marked = list(Holiday.objects.filter(day__gte=today).order_by("day")[:4])
    later_today = [e for e in todays if e.all_day or e.end > now]
    home = Calendar.objects.filter(is_default=True).first()
    return {
        "today_events": todays,
        "later_today": later_today,
        "next": nxt,
        "next_in": (nxt.first_day - today).days if nxt else None,
        "next_away": _away(nxt.first_day, today) if nxt else "",
        "gym": gym_planned,
        "lamps": lamps,
        "gym_planned_n": len(gym_days),
        "gym_done_n": len(gym_days & done_days),
        "glance": glance,
        "marked": marked,
        "sync_on": sync.enabled(),
        "synced": home.last_synced_at if home else None,
        "sync_error": home.last_error if home else "",
        "feeds": Calendar.objects.exclude(feed_url="").filter(shown=True),
    }


def context(request) -> dict:
    show_did = request.GET.get("did", "1") != "0"
    today = days.today()
    now = timezone.localtime()
    this_week = out_page.week_start(today)
    week = out_page.parse_week(request.GET.get("week", ""), today)
    last = week + timedelta(days=6)
    events = services.between(week, last)
    did = _did(week, last)
    off = services.holidays(week, last)
    return {
        "show_did": show_did,
        "today": today,
        "week": week,
        "week_end": last,
        "strip": _strip(week, this_week),
        "did_toggle": f"{reverse('calendar:agenda')}?week={week.isoformat()}"
        f"&did={'0' if show_did else '1'}",
        "side": _side(today, now, week, off, did),
        "side_v": "b" if request.GET.get("side") == "b" else "a",
        "grid": _grid(week, events, did, today, now, show_did, off),
        "phone_rows": _rows(week, last, events, did, today, show_did, off),
        "open_event": request.GET.get("event", "")
        if request.GET.get("event", "").isdigit()
        else "",
    }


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
