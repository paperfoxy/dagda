from django.apps import AppConfig


class MealsConfig(AppConfig):
    name = "trackers.meals"
    label = "meals"
    verbose_name = "Meals"

    def ready(self):
        from agent.registry import registry
        from trackers.meals.tracker import MealsTracker

        registry.register(MealsTracker())
