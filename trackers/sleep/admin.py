from django.contrib import admin

from trackers.sleep.models import Night


@admin.register(Night)
class NightAdmin(admin.ModelAdmin):
    list_display = ("woke_at", "asleep_at", "quality", "source")
    list_filter = ("source",)
    raw_id_fields = ("source_entry", "source_job")
