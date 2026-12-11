from django.contrib import admin

from trackers.goals.models import Goal


@admin.register(Goal)
class GoalAdmin(admin.ModelAdmin):
    list_display = ("metric", "direction", "target", "period", "starts_on", "ends_on")
    list_filter = ("metric",)
