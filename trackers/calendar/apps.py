from django.apps import AppConfig


class CalendarConfig(AppConfig):
    name = "trackers.calendar"
    label = "calendar"
    verbose_name = "Calendar"

    def ready(self):
        from agent.registry import registry
        from trackers.calendar.tracker import CalendarTracker

        registry.register(CalendarTracker())
