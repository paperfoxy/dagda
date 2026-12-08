from django.contrib import admin

from trackers.calendar.models import Calendar, Event

admin.site.register(Calendar)


@admin.register(Event)
class EventAdmin(admin.ModelAdmin):
    list_display = ("title", "start", "end", "all_day", "category", "source", "cancelled_at")
    list_filter = ("category", "source", "calendar")
    search_fields = ("title", "location", "notes")
