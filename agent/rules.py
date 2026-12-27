"""Rules brigit and the person agreed on (Ben, 27 Dec: "brigit should be able to suggest new
rules if it thinks something new may be valuable").

brigit suggests one with suggest_rule, or at the end of its summary when it condenses. It waits
in the bell and counts for nothing until they say yes. The ones they turned down are kept, so
brigit knows not to bring them up again.

They are told in a message, never in the fixed rules at the top: a change up there would make
brigit read everything again, half an hour or more (agent.conversation)."""

from __future__ import annotations

from agent.contract import ToolResult
from agent.notes import normalise
from journal.models import Rule

MAX_LENGTH = 300  # characters, for a rule and for why
MAX_WAITING = 3  # suggestions in the bell at once
TITLES = {
    Rule.State.ON: "Rules they agreed to, on top of yours:",
    Rule.State.SUGGESTED: "Rules you suggested that wait for their answer:",
    Rule.State.DECLINED: "Rules you suggested that they turned down:",
}


def known() -> dict[str, list[str]]:
    """Every rule as brigit knows it: {"5": ["on", "Four digits are a time."]}."""
    return {str(r.pk): [r.state, r.text] for r in Rule.objects.order_by("pk")}


def opening(rules: dict[str, list[str]] | None = None) -> str:
    """All of them, for the start of a conversation or a message that stands alone."""
    rules = known() if rules is None else rules
    parts = []
    for state, title in TITLES.items():
        if lines := [f"- {text}" for was, text in rules.values() if was == state]:
            parts.append("\n".join([title, *lines]))
    return "\n\n".join(parts)


def changes(before: dict[str, list[str]], now: dict[str, list[str]]) -> str:
    """What to say when they agreed to, reworded, removed or turned down a rule since."""
    lines = []
    for key, (state, text) in now.items():
        was, old = before.get(key, ["", ""])
        if [was, old] == [state, text] or state == Rule.State.SUGGESTED:
            continue
        if state == Rule.State.DECLINED:
            lines.append(f"- They turned down: {text}")
        elif was == state:
            lines.append(f"- Reworded, from “{old}” to: {text}")
        else:
            lines.append(f"- They agreed to: {text}")
    gone = [text for key, (state, text) in before.items() if state == "on" and key not in now]
    lines += [f"- No longer a rule: {text}" for text in gone]
    return "\n".join(["Changes to your rules with them:", *lines]) if lines else ""


def suggest(text: str, why: str, entry) -> ToolResult:
    """Put a suggestion in the bell, or say why there is no need to."""
    text, why = " ".join(text.split()), " ".join(why.split())
    key = normalise(text)
    same = next((r for r in Rule.objects.all() if normalise(r.text) == key), None)
    if same is not None:
        already = {
            Rule.State.ON: "That is already a rule.",
            Rule.State.SUGGESTED: "You already suggested that. It is waiting for them.",
            Rule.State.DECLINED: "They turned that one down before.",
        }
        return ToolResult(False, already[same.state])
    if Rule.objects.filter(state=Rule.State.SUGGESTED).count() >= MAX_WAITING:
        return ToolResult(False, "Enough suggestions are waiting for them. Leave it for later.")
    Rule.objects.create(text=text, why=why, entry=entry)
    return ToolResult(True, f"Suggested: “{text}” It counts once they agree. Carry on.")
