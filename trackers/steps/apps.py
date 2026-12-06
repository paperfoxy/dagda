from django.apps import AppConfig


class StepsConfig(AppConfig):
    name = "trackers.steps"
    label = "steps"
    verbose_name = "Steps"

    def ready(self):
        from agent.registry import registry
        from trackers.steps.tracker import StepsTracker

        registry.register(StepsTracker())
