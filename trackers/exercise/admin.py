from django.contrib import admin

from trackers.exercise.models import ExerciseType, Set, Workout, WorkoutExercise


@admin.register(ExerciseType)
class ExerciseTypeAdmin(admin.ModelAdmin):
    search_fields = ("name",)


class WorkoutExerciseInline(admin.TabularInline):
    model = WorkoutExercise
    extra = 0


@admin.register(Workout)
class WorkoutAdmin(admin.ModelAdmin):
    list_display = ("started_at", "name", "source")
    list_filter = ("source",)
    raw_id_fields = ("source_entry",)
    inlines = [WorkoutExerciseInline]


class SetInline(admin.TabularInline):
    model = Set
    extra = 0


@admin.register(WorkoutExercise)
class WorkoutExerciseAdmin(admin.ModelAdmin):
    list_display = ("workout", "exercise", "order")
    inlines = [SetInline]
