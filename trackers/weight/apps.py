from django.apps import AppConfig


class WeightConfig(AppConfig):
    name = "trackers.weight"
    label = "weight"
    verbose_name = "Weight"

    def ready(self):
        from agent.registry import registry
        from trackers.weight.tracker import WeightTracker

        registry.register(WeightTracker())
