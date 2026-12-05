from django.contrib import admin

from devices.models import Device


@admin.register(Device)
class DeviceAdmin(admin.ModelAdmin):
    list_display = ("name", "token_hint", "allow_entries", "last_used_at", "revoked_at")
    readonly_fields = ("token_hash", "token_hint", "created_at", "last_used_at")
