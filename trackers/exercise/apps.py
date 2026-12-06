from django.apps import AppConfig


class ExerciseConfig(AppConfig):
    name = "trackers.exercise"
    label = "exercise"
    verbose_name = "Gym"

    def ready(self):
        from agent.registry import registry
        from trackers.exercise.tracker import ExerciseTracker

        registry.register(ExerciseTracker())

        from trackers.exercise import signals  # noqa: F401
