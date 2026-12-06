from django.contrib import admin

from trackers.weight.models import WeighIn


@admin.register(WeighIn)
class WeighInAdmin(admin.ModelAdmin):
    list_display = ("measured_at", "weight_kg", "fat_kg", "muscle_kg", "water_pct", "source")
    list_filter = ("source",)
    raw_id_fields = ("source_entry", "source_job")
