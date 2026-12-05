"""Sending alerts (Phase 5).

Every alert lands in the bell drawer's Alerts tab (journal.Alert). An alert of a type
that is switched on is also pushed to ntfy by the worker, which holds pushes during
quiet hours (sending one digest when they end) and stops at the daily cap.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime

import requests
from django.conf import settings
from django.utils import timezone

from agent.contract import AlertEvent, AlertType
from agent.registry import tracker_alert_types
from alerts.core import CORE_TYPES
from alerts.models import AlertPrefs, AlertSetting, PushLog
from dagda import days
from journal.models import Alert

logger = logging.getLogger(__name__)

CORE_GROUP = ("dagda", "Dagda")


@dataclass
class Declared:
    key: str  # "exercise.no_workout"
    group: str  # "Exercise"
    type: AlertType

    def defaults(self) -> dict[str, int]:
        return {p.key: p.default for p in self.type.params}


def declared() -> list[Declared]:
    """Dagda's alert types, then each enabled tracker's."""
    found = [Declared(f"{CORE_GROUP[0]}.{t.key}", CORE_GROUP[1], t) for t in CORE_TYPES]
    found += [Declared(f"{tr.slug}.{t.key}", tr.name, t) for tr, t in tracker_alert_types()]
    return found


def find(key: str) -> Declared | None:
    return next((d for d in declared() if d.key == key), None)


def setting(d: Declared, rows: dict[str, AlertSetting] | None = None) -> tuple[bool, dict]:
    """Whether a type is on, and its numbers (defaults filled in)."""
    row = (
        (rows or {}).get(d.key)
        if rows is not None
        else AlertSetting.objects.filter(key=d.key).first()
    )
    params = d.defaults()
    if row is None:
        return d.type.default_on, params
    for p in d.type.params:
        value = row.params.get(p.key)
        if isinstance(value, int) and p.min <= value <= p.max:
            params[p.key] = value
    return row.enabled, params


def ntfy_ready() -> bool:
    return bool(settings.NTFY_URL and settings.NTFY_TOPIC)


def notify(key: str, event: AlertEvent) -> Alert | None:
    """Record an alert of a declared type, and queue its push if the type is on.
    Returns None for a repeat of an event already recorded (same dedupe)."""
    if event.dedupe and Alert.objects.filter(kind=key, dedupe=event.dedupe).exists():
        return None
    d = find(key)
    on = setting(d)[0] if d else False
    push = Alert.Push.PENDING if on and ntfy_ready() and AlertPrefs.load().push_on else ""
    return Alert.objects.create(
        text=event.text[:300],
        level=Alert.Level.ERROR if event.error else Alert.Level.OK,
        url=event.url[:200],
        kind=key,
        dedupe=event.dedupe[:80],
        push=push,
        in_bell=event.in_bell,
    )


# --- ntfy ---------------------------------------------------------------------


def _click(url: str) -> str:
    base = settings.PUBLIC_URL
    if not url or not base:
        return ""
    return base + url if url.startswith("/") else url


def send(
    title: str, body: str, *, url: str = "", error: bool = False, test: bool = False
) -> PushLog:
    """Publish one message to ntfy (JSON publishing, so any text is fine)."""
    payload = {
        "topic": settings.NTFY_TOPIC,
        "title": title[:120],
        "message": body[:2000],
        "tags": ["warning"] if error else ["bell"],
        "priority": 4 if error else 3,
    }
    click = _click(url)
    if click:
        payload["click"] = click
    headers = {}
    auth = None
    if settings.NTFY_TOKEN:
        headers["Authorization"] = f"Bearer {settings.NTFY_TOKEN}"
    elif settings.NTFY_USER:
        auth = (settings.NTFY_USER, settings.NTFY_PASSWORD)
    error_text = ""
    try:
        response = requests.post(
            settings.NTFY_URL,
            json=payload,
            headers=headers,
            auth=auth,
            timeout=settings.NTFY_TIMEOUT_S,
        )
        if response.status_code >= 300:
            error_text = f"ntfy answered {response.status_code}: {response.text[:200]}"
    except requests.RequestException as exc:
        error_text = f"{exc.__class__.__name__}: {exc}"[:300]
    if error_text:
        logger.warning("ntfy push failed: %s", error_text)
    return PushLog.objects.create(
        title=payload["title"],
        body=payload["message"],
        ok=not error_text,
        error=error_text,
        test=test,
    )


def sent_today(now: datetime) -> int:
    start = days.day_start(days.today(now))
    return PushLog.objects.filter(ok=True, test=False, sent_at__gte=start).count()


def _title(alert: Alert) -> str:
    d = find(alert.kind)
    return f"Dagda · {d.type.name}" if d else "Dagda"


def deliver(now: datetime | None = None) -> int:
    """Send waiting pushes, following quiet hours and the daily cap. Returns how many
    messages went to ntfy."""
    now = now or timezone.now()
    prefs = AlertPrefs.load()
    pending = list(Alert.objects.filter(push=Alert.Push.PENDING).order_by("id"))
    held = list(Alert.objects.filter(push=Alert.Push.HELD).order_by("id"))
    if not (pending or held):
        return 0
    if not ntfy_ready() or not prefs.push_on:
        Alert.objects.filter(push__in=[Alert.Push.PENDING, Alert.Push.HELD]).update(push="")
        return 0
    if prefs.is_quiet(timezone.localtime(now).time()):
        Alert.objects.filter(pk__in=[a.pk for a in pending]).update(push=Alert.Push.HELD)
        return 0
    sent = 0
    if held:
        # Quiet hours are over: one message for everything that waited.
        if prefs.over_cap(sent_today(now)):
            Alert.objects.filter(pk__in=[a.pk for a in held]).update(push=Alert.Push.CAPPED)
        else:
            lines = [f"• {a.text}" for a in held]
            title = _title(held[0]) if len(held) == 1 else f"Dagda · {len(held)} alerts overnight"
            log = send(title, "\n".join(lines), url=held[0].url if len(held) == 1 else "/")
            status = Alert.Push.SENT if log.ok else Alert.Push.FAILED
            Alert.objects.filter(pk__in=[a.pk for a in held]).update(push=status)
            sent += 1
    for alert in pending:
        if prefs.over_cap(sent_today(now)):
            Alert.objects.filter(pk=alert.pk).update(push=Alert.Push.CAPPED)
            continue
        log = send(_title(alert), alert.text, url=alert.url, error=alert.level == Alert.Level.ERROR)
        Alert.objects.filter(pk=alert.pk).update(
            push=Alert.Push.SENT if log.ok else Alert.Push.FAILED
        )
        sent += 1
    return sent


def run_checks(now: datetime | None = None) -> int:
    """Run every switched-on type's check and record what it finds."""
    now = now or timezone.now()
    rows = {row.key: row for row in AlertSetting.objects.all()}
    made = 0
    for d in declared():
        if d.type.check is None:
            continue
        on, params = setting(d, rows)
        if not on:
            continue
        try:
            events = d.type.check(now, params)
        except Exception:  # one broken check must not stop the others
            logger.exception("Alert check %s failed", d.key)
            continue
        for event in events:
            if notify(d.key, event):
                made += 1
    return made


def tick(now: datetime | None = None) -> None:
    """Called by the worker about once a minute."""
    now = now or timezone.now()
    run_checks(now)
    deliver(now)
