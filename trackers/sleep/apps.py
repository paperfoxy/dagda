from django.apps import AppConfig


class SleepConfig(AppConfig):
    name = "trackers.sleep"
    label = "sleep"
    verbose_name = "Sleep"

    def ready(self):
        from agent.registry import registry
        from trackers.sleep.tracker import SleepTracker

        registry.register(SleepTracker())
