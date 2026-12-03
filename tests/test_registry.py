import pytest
from django.core.exceptions import ImproperlyConfigured
from pydantic import BaseModel

from agent.contract import Tool, ToolResult, Tracker
from agent.registry import Registry, registry


class NoArgs(BaseModel):
    pass


def _tool(name, kind="write", description="Does a thing"):
    return Tool(name, description, NoArgs, lambda ctx, args: ToolResult(True, "ok"), kind)


def _tracker(slug="demo", tools=None, description="Demo tracker"):
    class Demo(Tracker):
        def tools(self):
            return tools if tools is not None else [_tool("write_it"), _tool("read_it", "read")]

    t = Demo()
    t.slug, t.name, t.description = slug, slug.title(), description
    return t


def test_exercise_tracker_is_registered():
    tracker = registry.get("exercise")
    assert tracker is not None
    names = {spec["function"]["name"] for spec in registry.tool_specs("exercise", "change")}
    assert names == {
        "log_workout",
        "delete_workout",
        "update_workout",
        "replace_sets",
        "remove_exercise",
        "find_workouts",
    }


def test_tool_schemas_are_compact():
    import json

    specs = registry.tool_specs("exercise", "change")
    text = json.dumps(specs)
    assert '"title"' not in text
    assert '"anyOf"' not in text
    assert len(text) < 5000  # about 6,700 characters before compacting
    log = next(s for s in specs if s["function"]["name"] == "log_workout")
    props = log["function"]["parameters"]["properties"]
    assert props["start_time"] == {"type": "string", "description": "HH:MM, 24-hour, if known"}
    assert "whole workout" in props["duration_minutes"]["description"]


def test_every_registered_tool_has_a_valid_spec():
    for tracker in registry.all():
        for mode in ("change", "ask"):
            for spec in registry.tool_specs(tracker.slug, mode):
                fn = spec["function"]
                assert fn["description"]
                assert fn["parameters"]["type"] == "object"


@pytest.mark.parametrize(
    "bad",
    [
        _tracker(slug="Bad Slug"),
        _tracker(description=""),
        _tracker(tools=[_tool("dup"), _tool("dup")]),
        _tracker(tools=[_tool("has__separator")]),
        _tracker(tools=[_tool("nodesc", description="")]),
    ],
)
def test_register_rejects_bad_trackers(bad):
    with pytest.raises(ImproperlyConfigured):
        Registry().register(bad)


def test_duplicate_slug_rejected():
    reg = Registry()
    reg.register(_tracker())
    with pytest.raises(ImproperlyConfigured):
        reg.register(_tracker())


def test_ask_mode_only_gets_read_tools(settings):
    settings.DAGDA_TRACKERS = ["demo"]
    reg = Registry()
    reg.register(_tracker())
    assert [t.name for t in reg.tools_for("demo", "ask")] == ["read_it"]
    assert reg.resolve("demo", "ask", "write_it") is None
    assert reg.resolve("demo", "change", "write_it").name == "write_it"
    # older prefixed names from saved conversations, and the old "log" mode
    assert reg.resolve("demo", "log", "demo__write_it").name == "write_it"
    assert reg.resolve("demo", "change", "other__write_it") is None


def test_disabled_tracker_is_hidden(settings):
    reg = Registry()
    reg.register(_tracker())
    settings.DAGDA_TRACKERS = ["exercise"]
    assert reg.get("demo") is None
    assert reg.enabled() == []
