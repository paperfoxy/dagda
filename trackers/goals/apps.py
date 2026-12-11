from django.apps import AppConfig


class GoalsConfig(AppConfig):
    name = "trackers.goals"
    label = "goals"
    verbose_name = "Goals"

    def ready(self):
        from agent.registry import registry
        from trackers.goals.tracker import GoalsTracker

        registry.register(GoalsTracker())
