from django.contrib import admin, messages

from trackers.exercise.models import ExerciseType, Set, Workout, WorkoutExercise
from trackers.exercise.services import merge_workouts


@admin.register(ExerciseType)
class ExerciseTypeAdmin(admin.ModelAdmin):
    search_fields = ("name",)
    list_display = ("name", "met")
    list_editable = ("met",)


class WorkoutExerciseInline(admin.TabularInline):
    model = WorkoutExercise
    extra = 0


@admin.register(Workout)
class WorkoutAdmin(admin.ModelAdmin):
    list_display = ("started_at", "name", "source")
    list_filter = ("source",)
    raw_id_fields = ("source_entry",)
    inlines = [WorkoutExerciseInline]
    actions = ["merge_selected"]

    @admin.action(description="Merge selected workouts into one session")
    def merge_selected(self, request, queryset):
        try:
            target = merge_workouts(list(queryset))
        except ValueError as exc:
            self.message_user(request, str(exc), messages.ERROR)
            return
        self.message_user(request, f"Merged into {target}.")


class SetInline(admin.TabularInline):
    model = Set
    extra = 0


@admin.register(WorkoutExercise)
class WorkoutExerciseAdmin(admin.ModelAdmin):
    list_display = ("workout", "exercise", "order")
    inlines = [SetInline]
