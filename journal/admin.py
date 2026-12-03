from django.contrib import admin

from journal.models import Entry, Job, Profile, ToolCallLog


class JobInline(admin.TabularInline):
    model = Job
    fk_name = "entry"
    fields = ("kind", "tracker", "mode", "instruction", "status", "attempts", "result", "error")
    readonly_fields = fields
    extra = 0
    can_delete = False


@admin.register(Entry)
class EntryAdmin(admin.ModelAdmin):
    list_display = ("created_at", "text", "source")
    search_fields = ("text",)
    inlines = [JobInline]


class ToolCallInline(admin.TabularInline):
    model = ToolCallLog
    fields = ("tool", "ok", "message", "duration_ms", "arguments")
    readonly_fields = fields
    extra = 0
    can_delete = False


@admin.register(Job)
class JobAdmin(admin.ModelAdmin):
    list_display = ("id", "kind", "tracker", "status", "attempts", "entry", "updated_at")
    list_filter = ("status", "kind", "tracker")
    raw_id_fields = ("entry", "parent")
    inlines = [ToolCallInline]


@admin.register(Profile)
class ProfileAdmin(admin.ModelAdmin):
    list_display = ("user", "body_weight_kg", "updated_at")
