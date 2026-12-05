from django.apps import AppConfig


class ActivityConfig(AppConfig):
    name = "trackers.activity"
    label = "activity"
    verbose_name = "Activity"

    def ready(self):
        from agent.registry import registry
        from trackers.activity.tracker import ActivityTracker

        registry.register(ActivityTracker())
