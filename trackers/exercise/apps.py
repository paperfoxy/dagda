from django.apps import AppConfig


class ExerciseConfig(AppConfig):
    name = "trackers.exercise"
    label = "exercise"
    verbose_name = "Exercise"

    def ready(self):
        from agent.registry import registry
        from trackers.exercise.tracker import ExerciseTracker

        registry.register(ExerciseTracker())
