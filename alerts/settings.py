"""The Alerts section of Settings: what it shows, and saving it with the rest of the
settings form (field names start with "al_")."""

from __future__ import annotations

from datetime import time

from django.conf import settings as django_settings
from django.utils import timezone

from alerts import service
from alerts.models import AlertPrefs, AlertSetting, PushLog


def _time(value: str | None) -> time | None:
    try:
        hours, minutes = (int(p) for p in (value or "").split(":")[:2])
        return time(hours, minutes)
    except ValueError:
        return None


def context() -> dict:
    prefs = AlertPrefs.load()
    rows = {row.key: row for row in AlertSetting.objects.all()}
    groups: dict[str, list[dict]] = {}
    for d in service.declared():
        on, params = service.setting(d, rows)
        groups.setdefault(d.group, []).append(
            {
                "key": d.key,
                "field": d.key.replace(".", "__"),
                "type": d.type,
                "on": on,
                "params": [
                    {
                        "p": p,
                        "value": params[p.key],
                        "field": f"{d.key.replace('.', '__')}__{p.key}",
                    }
                    for p in d.type.params
                ],
            }
        )
    now = timezone.now()
    return {
        "alert_prefs": prefs,
        "alert_groups": list(groups.items()),
        "ntfy_ready": service.ntfy_ready(),
        "ntfy_where": f"{django_settings.NTFY_URL.split('://')[-1]}/{django_settings.NTFY_TOPIC}"
        if service.ntfy_ready()
        else "",
        "ntfy_auth": "token"
        if django_settings.NTFY_TOKEN
        else "password"
        if django_settings.NTFY_USER
        else "none",
        "pushes_today": service.sent_today(now),
        "last_push": PushLog.objects.first(),
    }


def save(data, *, commit: bool = True) -> list[str]:
    """Check the Alerts section of the settings form's POST data and, if nothing is wrong
    and `commit` is on, save it. Returns problems (nothing is saved when there are any)."""
    if "al_present" not in data:  # the form came from somewhere without the section
        return []
    errors = []
    start, end = _time(data.get("al_quiet_start")), _time(data.get("al_quiet_end"))
    if start is None or end is None:
        errors.append("Quiet hours need two times, like 22:00 and 07:00.")
    raw_cap = (data.get("al_daily_cap") or "").strip()
    cap = None
    try:
        cap = int(raw_cap) if raw_cap else None
        if cap is not None and not 1 <= cap <= 50:
            raise ValueError
    except ValueError:
        errors.append("The daily cap must be 1 to 50, or empty for no cap.")
    rows: list[tuple[str, dict, bool]] = []
    for d in service.declared():
        field = d.key.replace(".", "__")
        params = {}
        for p in d.type.params:
            raw = data.get(f"al_{field}__{p.key}", "")
            try:
                value = int(raw)
            except ValueError:
                value = p.default
            if not p.min <= value <= p.max:
                errors.append(f"{d.type.name}: {p.label.lower()} must be {p.min} to {p.max}.")
            params[p.key] = value
        rows.append((d.key, params, data.get(f"al_{field}") == "on"))
    if errors or not commit:
        return errors
    prefs = AlertPrefs.load()
    prefs.push_on = data.get("al_push_on") == "on"
    prefs.quiet_on = data.get("al_quiet_on") == "on"
    prefs.quiet_start, prefs.quiet_end = start, end
    prefs.daily_cap = cap
    prefs.save()
    for key, params, enabled in rows:
        AlertSetting.objects.update_or_create(
            key=key, defaults={"enabled": enabled, "params": params}
        )
    return errors
