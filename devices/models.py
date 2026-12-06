"""Devices that may use the API: Ben's phone, a water button, anything with a token."""

from __future__ import annotations

import hashlib
import secrets

from django.db import models
from django.utils import timezone

PREFIX = "dgd_"


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class DeviceQuerySet(models.QuerySet):
    def active(self):
        return self.filter(revoked_at__isnull=True)


class Device(models.Model):
    """One named token. Only a hash of the token is kept; it is shown once, when made.
    Revoking keeps the row so history still says which device sent an entry."""

    name = models.CharField(max_length=60)
    token_hash = models.CharField(max_length=64, unique=True)
    token_hint = models.CharField(max_length=8, help_text="Last characters, to tell tokens apart.")
    allow_entries = models.BooleanField(
        default=True, help_text="May send free text to brigit (POST /api/entries)."
    )
    allow_health = models.BooleanField(
        default=False,
        help_text="May send Health Connect data from the HC Webhook app (POST /api/health).",
    )
    actions = models.JSONField(
        default=list, blank=True, help_text='Quick actions it may run, e.g. ["meals.log"].'
    )
    created_at = models.DateTimeField(auto_now_add=True)
    last_used_at = models.DateTimeField(null=True, blank=True)
    revoked_at = models.DateTimeField(null=True, blank=True)

    objects = DeviceQuerySet.as_manager()

    class Meta:
        ordering = ["name", "id"]

    def __str__(self) -> str:
        return self.name

    @classmethod
    def create_with_token(cls, name: str, **fields) -> tuple[Device, str]:
        token = PREFIX + secrets.token_urlsafe(32)
        device = cls.objects.create(
            name=name, token_hash=hash_token(token), token_hint=token[-4:], **fields
        )
        return device, token

    @classmethod
    def from_token(cls, token: str) -> Device | None:
        if not token.startswith(PREFIX):
            return None
        return cls.objects.active().filter(token_hash=hash_token(token)).first()

    def may_run(self, action: str) -> bool:
        return action in (self.actions or [])

    def revoke(self) -> None:
        self.revoked_at = timezone.now()
        self.save(update_fields=["revoked_at"])

    def touch(self) -> None:
        """Note the time of use, at most once a minute to keep writes down."""
        now = timezone.now()
        if self.last_used_at is None or (now - self.last_used_at).total_seconds() > 60:
            self.last_used_at = now
            Device.objects.filter(pk=self.pk).update(last_used_at=now)
