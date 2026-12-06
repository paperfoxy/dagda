from django.apps import AppConfig


class WaterConfig(AppConfig):
    name = "trackers.water"
    label = "water"
    verbose_name = "Water"

    def ready(self):
        from agent.registry import registry
        from trackers.water.tracker import WaterTracker

        registry.register(WaterTracker())
