"""Watch sessions follow Gym workouts (Ben, 6 Dec): saving a workout takes the watch
sessions that fit it out of Out and about; deleting one gives them back."""

from django.db.models.signals import post_save, pre_delete
from django.dispatch import receiver

from trackers.exercise.models import Workout


@receiver(post_save, sender=Workout, dispatch_uid="gym-claims-watch-sessions")
def claim_watch_sessions(sender, instance, raw=False, **kwargs):
    if raw:
        return
    from trackers.exercise import watch

    watch.claim(instance)


@receiver(pre_delete, sender=Workout, dispatch_uid="gym-releases-watch-sessions")
def release_watch_sessions(sender, instance, **kwargs):
    from trackers.exercise import watch

    watch.release(instance.watch_sessions.all())
