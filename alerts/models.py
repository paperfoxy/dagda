"""Alert settings (Phase 5): which alert types are on, their numbers, quiet hours and
the daily cap, plus a log of what went to ntfy."""

from __future__ import annotations

from datetime import time

from django.db import models


class AlertPrefs(models.Model):
    """One row: the rules every push follows."""

    push_on = models.BooleanField(default=True, help_text="Master switch for ntfy pushes.")
    # Ben (5 Dec): no quiet hours and no cap to start with, but both can be set.
    quiet_on = models.BooleanField(default=False)
    quiet_start = models.TimeField(default=time(22, 0))
    quiet_end = models.TimeField(default=time(7, 0))
    daily_cap = models.PositiveSmallIntegerField(
        null=True, blank=True, help_text="Most pushes a day; empty means no cap."
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "alert preferences"
        verbose_name_plural = "alert preferences"

    def __str__(self) -> str:
        return "Alert preferences"

    @classmethod
    def load(cls) -> AlertPrefs:
        prefs, _ = cls.objects.get_or_create(pk=1)
        return prefs

    def is_quiet(self, at: time) -> bool:
        start, end = self.quiet_start, self.quiet_end
        if not self.quiet_on or start == end:
            return False
        if start < end:
            return start <= at < end
        return at >= start or at < end  # over midnight, e.g. 22:00 to 07:00

    def over_cap(self, sent_today: int) -> bool:
        return self.daily_cap is not None and sent_today >= self.daily_cap


class AlertSetting(models.Model):
    """One alert type's switch and numbers. No row means its defaults."""

    key = models.CharField(max_length=64, unique=True)  # "exercise.no_workout"
    enabled = models.BooleanField()
    params = models.JSONField(default=dict, blank=True)

    def __str__(self) -> str:
        return f"{self.key} ({'on' if self.enabled else 'off'})"


class PushLog(models.Model):
    """One message sent to ntfy (a single alert, an overnight digest, or a test).
    The daily cap counts the ones that went through."""

    title = models.CharField(max_length=120)
    body = models.TextField()
    ok = models.BooleanField()
    error = models.CharField(max_length=300, blank=True)
    test = models.BooleanField(default=False)
    sent_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-sent_at", "-id"]

    def __str__(self) -> str:
        return f"{self.title} ({'ok' if self.ok else 'failed'})"
