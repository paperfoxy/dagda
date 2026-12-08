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


def _strip(week: date, this_week: date, keep: str = "") -> list[dict]:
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
                "url": f"{reverse('calendar:agenda')}?week={start.isoformat()}{keep}",
            }
        )
    return out


def _grid(
    week: date,
    events,
    did,
    today: date,
    now: datetime,
    show_did: bool,
    off: set[date],
    full: bool = False,
) -> dict:
    # the LCD's layout is fixed (Ben, 8 Dec): the same hours every week; anything earlier
    # or later sits at the top or bottom edge, still showing its real time
    lo, hi = (0, 24) if full else (GRID_FROM, GRID_TO)  # the 24h key (Ben, 8 Dec)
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
            if not e.first_day <= d <= e.last_day:
                continue
            s, f = timezone.localtime(e.start), timezone.localtime(e.end)
            # one sticker a day filling the time it covers that day (Ben, 8 Dec)
            multi = e.first_day != e.last_day
            a = s.hour * 60 + s.minute if d == e.first_day else lo * 60
            z = (f.date() - d).days * 1440 + f.hour * 60 + f.minute if d == e.last_day else hi * 60
            # part of it falls before or after the hours shown (Ben, 8 Dec: a sharpie mark)
            ra = a if d == e.first_day else 0
            rz = (z if d == e.last_day else 1440) if multi else a + e.minutes
            early, late = ra < lo * 60, rz > hi * 60
            if multi:
                a, z = max(a, lo * 60), min(z, hi * 60)
                if z - a < 80:  # room for the whole sticker (Ben, 8 Dec)
                    a, z = (a, a + 80) if a < hi * 60 - 80 else (hi * 60 - 80, hi * 60)
                mins = z - a
            else:
                # a sticker needs room for its words, and one past the edge for its sharpie
                least = 80 if not full and (early or late) else 55
                mins = min(max(e.minutes, least), span)
                a = min(max(a, lo * 60), hi * 60 - mins)
            if not multi:
                label = f"{s:%H:%M}"
            elif d == e.first_day:
                label = f"{s:%H:%M} →"
            elif d == e.last_day:
                label = f"→ {f:%H:%M}"
            else:
                label = f"{s:%a %H:%M} → {f:%a %H:%M}"
            blocks.append(
                {
                    "e": e,
                    "top": round((a - lo * 60) / span * 100, 2),
                    "height": round(mins / span * 100, 2),
                    "time": label,
                    "tilt": 0 if multi else _tilt(e.pk, d) // 3,  # a day's pieces line up
                    # the title is written at its own slant (Ben, 8 Dec: "the angle can change")
                    "ttilt": ((e.pk * 53 + d.toordinal() * 7) % 13) - 6,
                    "tshift": (e.pk * 29 + d.toordinal() * 5) % 9,
                    "end": f"{f:%H:%M}",
                    "from_before": multi and d != e.first_day,
                    "goes_on": multi and d != e.last_day,
                    "off": "" if full else ("up" if early else "down" if late else ""),
                    # the time beyond the edge, in sharpie by the arrow (Ben, 8 Dec)
                    # a piece carried on from the day before already says "→ 01:30"
                    "off_at": ""
                    if early and multi and d != e.first_day
                    else f"{s:%H%M}"
                    if early
                    else f"{f:%H%M}",
                    "a": a,
                    "z": a + mins,
                }
            )
        _lanes(blocks)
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
    return {
        "cols": cols,
        "hours": hours,
        "any_allday": any(c["allday"] for c in cols),
        "allday": _allday_row(week, events),
    }


def _lanes(blocks: list[dict]) -> None:
    """Stickers that overlap on the grid must all stay readable and tappable: ones that start
    within half an hour of each other go side by side, and one that starts later inside
    another is stuck on a little in from the left, so the one under it still shows."""
    blocks.sort(key=lambda b: (b["a"], -(b["z"] - b["a"])))
    groups: list[list[dict]] = []
    for b in blocks:
        g = groups[-1] if groups else None
        if g and b["a"] < g[0]["a"] + 30 and b["a"] < max(x["z"] for x in g):
            g.append(b)
        else:
            groups.append([b])
    placed: list[list[dict]] = []
    for g in groups:
        depth = sum(1 for p in placed if max(x["z"] for x in p) > g[0]["a"])
        for i, b in enumerate(g):
            b["lane"], b["lanes"], b["indent"] = i, len(g), depth
        placed.append(g)


def _allday_row(week: date, events) -> list[dict]:
    """The week's all-day row (Ben, 8 Dec): one long sticker across the days it covers,
    stacked in rows so they never overlap; cut square where it runs on past the week."""
    last = week + timedelta(days=6)
    rows: list[date] = []
    out = []
    for e in sorted((e for e in events if e.all_day), key=lambda e: (e.first_day, -e.minutes)):
        a, b = max(e.first_day, week), min(e.last_day, last)
        if a > b:
            continue
        row = next((i for i, upto in enumerate(rows) if upto < a), len(rows))
        if row == len(rows):
            rows.append(b)
        else:
            rows[row] = b
        out.append(
            {
                "e": e,
                "c0": (a - week).days + 2,
                "c1": (b - week).days + 3,
                "row": row + 1,
                "wide": b > a,
                "cut_l": e.first_day < week,
                "cut_r": e.last_day > last,
                "on": a,
            }
        )
    for a in out:
        a["shift"] = a["row"] - 1 - (len(rows) - 1) / 2  # spread up and down from the middle
        a["tilt"] = _tilt(a["e"].pk, a["on"]) // 3
    return out


def _on_day(e, d: date) -> int:
    """Minutes of a timed event that fall on day d (an event over midnight is split)."""
    a, z = max(e.start, services.midnight(d)), min(e.end, services.midnight(d + timedelta(days=1)))
    return max(0, round((z - a).total_seconds() / 60))


def _away(day: date, today: date) -> str:
    n = (day - today).days
    return {0: "today", 1: "tomorrow"}.get(n, f"in {n} days")


def _side(today: date, now: datetime, week: date, off: set[date]) -> dict:
    """The side third (Ben, 7 Dec): next up as the drawer's two readouts, then the week at a
    glance (kind dots, busy hours, a gym icon that is planned, done or missed, or a blue
    house for a session at home), then sync."""
    last = week + timedelta(days=6)
    coming = [e for e in services.between(today, today + timedelta(days=60)) if e.start > now]
    nxt = next((e for e in coming if not e.is_gym), None)
    week_events = services.between(week, last)
    gyms = services.gym_days(week, last, today)
    glance = []
    for i in range(7):
        d = week + timedelta(days=i)
        es = [e for e in week_events if e.first_day <= d <= e.last_day]
        busy = sum(_on_day(e, d) for e in es if not e.all_day)
        glance.append(
            {
                "day": d,
                "events": es,
                "busy_h": round(busy / 60, 1),
                "busy_pct": min(100, round(busy / (16 * 60) * 100)),
                "holiday": d in off,
                "today": d == today,
                "gym": gyms[d].state,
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


def _month_strip(first: date, today: date, keep: str = "") -> list[dict]:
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
                "url": f"{reverse('calendar:agenda')}?month={start:%Y-%m}{keep}",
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
    # always five weeks across, the layout never changes (Ben, 8 Dec); a 30th or 31st that
    # would need a sixth week wraps round into the empty top of the first column
    end = start + timedelta(days=34)
    events = services.between(start, start + timedelta(days=41))
    off = services.holidays(start, start + timedelta(days=41))
    gyms = services.gym_days(start, start + timedelta(days=41), today)
    tapes, straddles, laid = _laid(events, start, first, next_first - timedelta(days=1))
    weeks, slot = [], start
    while slot <= end:
        row = []
        for _ in range(7):
            later = slot + timedelta(days=35)
            d = (
                later
                if slot < first and (later.year, later.month) == (first.year, first.month)
                else slot
            )
            es = sorted(
                (e for e in events if e.first_day <= d <= e.last_day),
                key=lambda e: (not e.all_day, e.start),
            )
            gym_e = next((e for e in es if e.is_gym), None)
            # gym is its own small barbell sticker; tape and straddling stickers sit on the grid
            notes = [e for e in es if not e.is_gym and id(e) not in laid]
            busy = sum(_on_day(e, d) for e in es if not e.all_day)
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
                    "gym": gyms[d].state,
                    # a session at home: the gym sticker always shows, with a blue house
                    # sticker landing half over it (Ben, 8 Dec)
                    "gym_planned": bool(gyms[d].planned),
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
                    "wrap": d != slot,
                }
            )
            slot += timedelta(days=1)
        weeks.append(row)
    rows = [[week[i] for week in weeks] for i in range(7)]
    return {"first": first, "weeks": weeks, "rows": rows, "tapes": tapes, "straddles": straddles}


def _laid(events, start: date, first: date, last: date) -> tuple[list, list, set]:
    """Events over more than one day on the month (Ben, 8 Dec). A timed one into the next
    day is one sticker across the line between the two days. An all-day one over 2+ days,
    or a timed one over 3+, is a strip of tape from its first day to its last, laid down
    before the stickers; it breaks at the bottom of a week and carries on in the next."""
    tapes, straddles, laid = [], [], set()
    lanes: dict[int, list[int]] = {}
    for e in sorted(events, key=lambda e: (e.start, -e.minutes)):
        if e.is_gym:
            continue
        days = (e.last_day - e.first_day).days
        a, b = max(e.first_day, first), min(e.last_day, last)
        if days < 1 or a > b:
            continue
        if not e.all_day and days == 1:
            # straddles the line only when both days sit one above the other in a column
            if e.first_day.weekday() == 6 or a != e.first_day or b != e.last_day:
                continue
            col = (a - start).days // 7 % 5  # the sixth week wraps to the first
            row = a.weekday()
            straddles.append(
                {
                    "e": e,
                    "col": col + 2,
                    "row": row + 1,
                    "tilt": _tilt(e.pk, a),
                    "order": _order(e.pk, a),
                    "end": timezone.localtime(e.end),
                }
            )
            laid.add(id(e))
            continue
        if not e.all_day and days < 2:
            continue
        laid.add(id(e))
        d = a
        while d <= b:
            col = (d - start).days // 7 % 5
            seg_end = min(b, d + timedelta(days=6 - d.weekday()))
            r0, r1 = d.weekday(), seg_end.weekday()
            used = lanes.setdefault(col, [])
            lane = next((i for i, upto in enumerate(used) if upto < r0), len(used))
            if lane == len(used):
                used.append(r1)
            else:
                used[lane] = r1
            tapes.append(
                {
                    "e": e,
                    "col": col + 2,
                    "r0": r0 + 1,
                    "r1": r1 + 2,
                    "lane": lane,
                    "cut_top": d != e.first_day,
                    "cut_bottom": seg_end != e.last_day,
                    "on": d,
                    "order": _order(e.pk, d) % 6,
                    "end": timezone.localtime(e.end),
                }
            )
            d = seg_end + timedelta(days=1)
    return tapes, straddles, laid


def context(request) -> dict:
    show_did = request.GET.get("did") == "1"  # off unless asked for (Ben, 7 Dec)
    full = request.GET.get("full") == "1"  # the whole day, 00-24 (Ben, 8 Dec)
    # both keys stay as they are while you turn the drum or switch views
    keep = ("&did=1" if show_did else "") + ("&full=1" if full else "")
    agenda = reverse("calendar:agenda")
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
        "show_full": full,
        "strip": _strip(week, this_week, keep),
        "did_toggle": f"{agenda}?week={week.isoformat()}"
        + ("" if show_did else "&did=1")
        + ("&full=1" if full else ""),
        "full_toggle": f"{agenda}?week={week.isoformat()}"
        + ("&did=1" if show_did else "")
        + ("" if full else "&full=1"),
        "side": _side(today, now, week, off),
        "grid": _grid(week, events, did, today, now, show_did, off, full),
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
            month_strip=_month_strip(first, today, keep),
        )
    ctx["week_url"] = f"{agenda}?week={week.isoformat()}{keep}"
    ctx["month_url"] = f"{agenda}?month={week:%Y-%m}{keep}"
    return ctx


def _rows(first, last, events, did, today, show_did, off) -> list[dict]:
    rows = []
    d = first
    while d <= last:
        es = [e for e in events if e.first_day <= d <= e.last_day]
        es.sort(key=lambda e: (not e.all_day, e.start))
        gs = did.get(d, []) if show_did else []
        # every day shows, empty ones too (Ben, 8 Dec)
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
