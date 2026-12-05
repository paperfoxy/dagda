from django.contrib import admin

from trackers.activity.models import Activity


@admin.register(Activity)
class ActivityAdmin(admin.ModelAdmin):
    list_display = ("started_at", "kind", "duration_s", "distance_m", "effort", "source")
    list_filter = ("source", "effort")
    search_fields = ("kind", "notes")
    raw_id_fields = ("source_entry",)
