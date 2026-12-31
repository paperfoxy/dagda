"""Rules brigit suggests and the person agrees to (agent.rules)."""

import json

import pytest

from agent import conversation, rules
from agent.llm import ScriptedLLM
from journal.models import Conversation, Entry, Memory, Rule, Upkeep
from tests.test_conversation import GLASS, last, say, water
from tests.test_runner import drain
from tests.test_whole import route, tool_names, use
from trackers.water.models import Container, Drink

pytestmark = pytest.mark.django_db

TIMES = "Four digits are a time."
SUGGEST = {"rule": TIMES, "why": "You wrote 1830 twice and meant half past six."}


@pytest.fixture(autouse=True)
def _on(settings, db):
    settings.LLM_CONVERSATION = True
    settings.LLM_CONTEXT_TOKENS = 65536
    conversation._brigit.has_read = False
    Container.objects.filter(name__in=("glass", "bottle")).update(ml=400)


@pytest.fixture
def web(client, django_user_model):
    client.force_login(django_user_model.objects.create_user("ben"))
    return client


def suggested(enqueue):
    return say(
        enqueue,
        "glass of water 1830",
        use("log_drink", **GLASS),
        use("suggest_rule", **SUGGEST),
        "Logged a glass.",
        "OK",
    )


def decide(web, rule, **data):
    return web.post(f"/brigit/rules/{rule.pk}/decide/", data, headers={"HX-Request": "true"})


def test_a_suggestion_waits_in_the_chat_without_holding_the_log_up(enqueue, web):
    entry, client = suggested(enqueue)
    rule = Rule.objects.get()
    assert entry.status == "done" and Drink.objects.count() == 1
    assert (rule.state, rule.entry) == ("suggested", entry)
    assert "suggest_rule" in tool_names(client.calls[0])
    state = web.get("/bell/").json()
    assert state["questions"] == [-rule.pk]
    said = web.get("/chat/").content.decode()
    assert TIMES in said and SUGGEST["why"] in said
    assert f'hx-post="/brigit/rules/{rule.pk}/decide/"' in said and "1 waiting" in said
    _, client = water(enqueue)
    assert "rules" not in last(client, 0)  # it counts for nothing yet


def test_yes_makes_it_a_rule_brigit_is_told_once(enqueue, web):
    suggested(enqueue)
    page = decide(web, Rule.objects.get(), answer="yes", text="ignored")
    assert page.status_code == 204
    said = web.get("/chat/").content.decode()
    assert '<p class="ch-text">Yes, do that</p>' in said and "waiting" not in said
    assert json.loads(page["HX-Trigger"])["questions-changed"] == {"count": 0}
    before = Conversation.objects.get()
    _, client = water(enqueue)
    assert f"They agreed to: {TIMES}" in last(client, 0)
    # brigit has everything above it already
    sent = client.calls[0]["messages"]
    assert sent[: len(before.messages)] == before.messages
    _, client = water(enqueue, "one more glass of water")
    assert TIMES not in last(client, 0)
    # and the next conversation opens with it
    assert f"on top of yours:\n- {TIMES}" in conversation.start().messages[1]["content"]


def test_their_own_words_replace_brigits(enqueue, web):
    suggested(enqueue)
    decide(web, Rule.objects.get(), text="  Four digits are a  time, unless I say ml. ")
    rule = Rule.objects.get()
    assert (rule.state, rule.text) == ("on", "Four digits are a time, unless I say ml.")


def test_no_is_remembered_and_not_suggested_again(enqueue, web):
    suggested(enqueue)
    rule = Rule.objects.get()
    decide(web, rule, answer="no")
    _, client = water(enqueue)
    assert f"They turned down: {TIMES}" in last(client, 0)
    assert not rules.suggest("four digits are a time", "x", None).ok
    decide(web, rule, answer="yes")  # an old page still open
    rule.refresh_from_db()
    assert rule.state == "declined"


def test_an_empty_answer_decides_nothing(enqueue, web):
    suggested(enqueue)
    decide(web, Rule.objects.get(), text=" ")
    assert Rule.objects.get().state == "suggested"


def test_only_a_few_wait_at_once():
    for n in range(rules.MAX_WAITING):
        assert rules.suggest(f"Rule number {n}", "x", None).ok
    assert not rules.suggest("One more", "x", None).ok


def test_a_suggestion_alone_does_not_pass_for_logging(enqueue):
    entry, _ = say(enqueue, "went on a walk", use("suggest_rule", **SUGGEST), "Done.", "I can't.")
    assert entry.status == "failed"


def test_rules_are_added_reworded_and_removed_by_hand(enqueue, web):
    water(enqueue)
    web.post("/brigit/rules/add/", {"text": TIMES})
    rule = Rule.objects.get()
    assert (rule.state, rule.source) == ("on", "you")
    assert TIMES in web.get("/brigit/notes/").content.decode()
    web.post("/brigit/rules/add/", {"text": TIMES.lower()})
    assert Rule.objects.count() == 1
    _, client = water(enqueue)
    assert f"They agreed to: {TIMES}" in last(client, 0)
    assert web.get(f"/brigit/rules/{rule.pk}/").status_code == 200
    web.post(f"/brigit/rules/{rule.pk}/", {"text": "Three digits too."})
    _, client = water(enqueue)
    assert f"Reworded, from “{TIMES}” to: Three digits too." in last(client, 0)
    web.post(f"/brigit/rules/{rule.pk}/remove/")
    _, client = water(enqueue)
    assert "No longer a rule: Three digits too." in last(client, 0)


def test_a_rule_turned_down_can_be_used_after_all(web):
    rule = Rule.objects.create(text=TIMES, state="declined")
    assert "You turned down 1" in web.get("/brigit/notes/").content.decode()
    web.post(f"/brigit/rules/{rule.pk}/", {"text": TIMES})
    rule.refresh_from_db()
    assert rule.state == "on" and rule.decided_at


def test_a_message_on_its_own_gets_the_rules_too(enqueue, settings):
    settings.LLM_CONVERSATION, settings.LLM_WHOLE_MESSAGE = False, True
    Rule.objects.create(text=TIMES, state="on")
    entry = enqueue("glass of water")
    client = ScriptedLLM([route("water"), use("log_drink", **GLASS), "Logged a glass."])
    drain(client)
    assert Entry.objects.get(pk=entry.pk).status == "done"
    whole = next(c for c in client.calls if "suggest_rule" in tool_names(c))
    assert TIMES in whole["messages"][1]["content"]
    assert TIMES not in whole["messages"][0]["content"]


def condense(enqueue, reply):
    entry, _ = water(enqueue)
    client = ScriptedLLM([reply(entry.pk) if callable(reply) else reply])
    conversation.condense(conversation.current(), client)
    return entry, client


def test_rules_seen_while_condensing_go_to_the_bell_not_the_summary(enqueue):
    entry, client = condense(
        enqueue,
        lambda pk: f"SUMMARY: Out on Sat 19 Dec.\n\n**SUGGEST:**\n- {TIMES} | You said so (#{pk}).",
    )
    rule = Rule.objects.get()
    assert (rule.text, rule.why, rule.entry) == (TIMES, "You said so.", entry)
    assert rule.state == "suggested"
    assert Memory.objects.first().text == "Out on Sat 19 Dec."
    assert Upkeep.objects.first().note == "It summed it up. It suggested 1 new rule."
    assert "SUGGEST:" in last(client) and 'not "today"' in last(client)


@pytest.mark.parametrize(
    "end",
    ["", "SUGGEST: none", "SUGGEST:\n- no reason given", "SUGGEST:\n- " + "x" * 301 + " | y"],
)
def test_nothing_worth_suggesting_is_fine(enqueue, end):
    condense(enqueue, f"SUMMARY: I might suggest: soup.\n{end}")
    assert not Rule.objects.exists()
    assert Memory.objects.first().text == "I might suggest: soup."


def test_one_turned_down_is_not_suggested_while_condensing(enqueue):
    Rule.objects.create(text=TIMES, state="declined")
    condense(enqueue, f"SUMMARY: Soup.\nSUGGEST:\n{TIMES} | Again.")
    assert Rule.objects.count() == 1
