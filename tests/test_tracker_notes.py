"""The trackers' notes, written the way the opening is (Ben, 27 Dec): what is true, what
brigit can do and what has to hold."""

import re

import pytest

from agent import conversation, prompts, whole
from agent.registry import registry
from journal.models import Job

pytestmark = pytest.mark.django_db
TOOLS = {
    s["function"]["name"] for t in registry.all() for s in registry.tool_specs(t.slug, "change")
}
NOTES = [(t.slug, t.guidance_for("change")) for t in registry.all()]


@pytest.mark.parametrize("slug, notes", NOTES)
def test_notes_name_only_tools_there_are(slug, notes):
    verbs = "find|log|update|delete|remove|save|set|add|cancel|replace|rename|cook|stop|change"
    named = set(re.findall(rf"\b(?:{verbs})_[a-z_]+\b", notes))
    fields = {
        field
        for tool in registry.get(slug).tools()
        for field in re.findall(r'"(\w+)":', str(tool.args.model_json_schema()).replace("'", '"'))
    }
    assert named <= TOOLS | fields, named - TOOLS - fields


@pytest.mark.parametrize("slug, notes", NOTES)
def test_notes_say_what_belongs_and_speak_like_the_opening(slug, notes):
    assert not notes.startswith("-"), "the first line says what the tracker is for"
    for words in ("the person", "tracker context", "the task", "rules:", "listed below"):
        assert words not in notes


def test_the_running_conversation_says_what_each_tracker_is_for():
    system, _ = conversation._fixed(conversation._stand_in())
    for tracker in registry.enabled():
        assert f"## {tracker.name} ({tracker.slug})\n{tracker.guidance.strip()}\n" in system
    assert "An example from start to finish" in system


def test_the_last_button_comes_before_the_notes_for_changes():
    rules = whole.tracker_rules(registry.get("exercise"), Job(mode="change"))
    assert rules.index("is Out and about") < rules.index(prompts.LEAVE_BLANK)
    assert rules.index(prompts.LEAVE_BLANK) < rules.index("What has to hold:")


def test_a_question_gets_no_example_of_logging():
    ask = prompts.whole_system(mode="ask", rules="", others="")
    assert "An example from start" not in ask and "\n\n\n" not in ask
