from django.contrib import admin

from trackers.water.models import Container, Drink


@admin.register(Drink)
class DrinkAdmin(admin.ModelAdmin):
    list_display = ("drunk_at", "ml", "kind", "container", "count", "source")
    list_filter = ("kind", "source")
    raw_id_fields = ("source_entry", "source_job")


@admin.register(Container)
class ContainerAdmin(admin.ModelAdmin):
    list_display = ("name", "ml", "order")
