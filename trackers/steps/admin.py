from django.contrib import admin

from trackers.steps.models import StepDay


@admin.register(StepDay)
class StepDayAdmin(admin.ModelAdmin):
    list_display = ("day", "count", "source", "updated_at")
    list_filter = ("source",)
    raw_id_fields = ("source_entry", "source_job")
