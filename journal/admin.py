import json

from django.contrib import admin
from django.utils.html import format_html

from journal.models import Clarification, Entry, Job, LLMCallLog, Profile, Rule, ToolCallLog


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


class LLMCallInline(admin.TabularInline):
    model = LLMCallLog
    fields = ("link", "kind", "duration_ms", "prompt_tokens", "completion_tokens", "short")
    readonly_fields = fields
    extra = 0
    can_delete = False

    @admin.display(description="Call")
    def link(self, obj):
        return format_html('<a href="/admin/journal/llmcalllog/{}/change/">#{}</a>', obj.pk, obj.pk)

    @admin.display(description="Reply")
    def short(self, obj):
        text = obj.error or obj.content or json.dumps(obj.tool_calls)
        return text[:160]


@admin.register(Job)
class JobAdmin(admin.ModelAdmin):
    list_display = ("id", "kind", "tracker", "status", "attempts", "entry", "updated_at")
    list_filter = ("status", "kind", "tracker")
    raw_id_fields = ("entry", "parent")
    inlines = [LLMCallInline, ToolCallInline]


def _pretty(value) -> str:
    return format_html(
        '<pre style="white-space:pre-wrap;max-width:100%">{}</pre>',
        json.dumps(value, indent=2, ensure_ascii=False) if not isinstance(value, str) else value,
    )


@admin.register(LLMCallLog)
class LLMCallLogAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "created_at",
        "job",
        "kind",
        "duration_ms",
        "prompt_tokens",
        "completion_tokens",
        "has_error",
    )
    list_filter = ("kind", "job__tracker", "job__kind")
    search_fields = ("content", "reasoning", "error", "job__entry__text")
    list_select_related = ("job",)
    exclude = ("request", "response", "tool_calls", "content", "reasoning")
    readonly_fields = (
        "job",
        "kind",
        "created_at",
        "duration_ms",
        "prompt_tokens",
        "completion_tokens",
        "error",
        "content_view",
        "reasoning_view",
        "tool_calls_view",
        "messages_view",
        "response_view",
        "tools_view",
    )

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    @admin.display(boolean=True, description="Error")
    def has_error(self, obj):
        return bool(obj.error)

    @admin.display(description="Reply text")
    def content_view(self, obj):
        return _pretty(obj.content or "")

    @admin.display(description="Thinking")
    def reasoning_view(self, obj):
        return _pretty(obj.reasoning or "")

    @admin.display(description="Tool calls")
    def tool_calls_view(self, obj):
        return _pretty(obj.tool_calls)

    @admin.display(description="Messages sent")
    def messages_view(self, obj):
        return _pretty(obj.request.get("messages", []))

    @admin.display(description="Raw response from the server")
    def response_view(self, obj):
        return _pretty(obj.response) if obj.response is not None else "-"

    @admin.display(description="Tools or schema offered")
    def tools_view(self, obj):
        return _pretty(obj.request.get("tools") or obj.request.get("schema") or [])


@admin.register(Profile)
class ProfileAdmin(admin.ModelAdmin):
    list_display = ("user", "height_cm", "updated_at")


@admin.register(Rule)
class RuleAdmin(admin.ModelAdmin):
    list_display = ("text", "state", "source", "created_at")
    list_filter = ("state",)


@admin.register(Clarification)
class ClarificationAdmin(admin.ModelAdmin):
    list_display = ("created_at", "question", "status", "answer", "job")
    list_filter = ("status",)
    readonly_fields = ("job", "tool_call_id", "created_at", "answered_at")
