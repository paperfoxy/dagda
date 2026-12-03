"""LLM client factories referenced by dotted path in tests."""

import json

from agent.llm import ScriptedLLM

REPLIES: list = []


def scripted():
    return ScriptedLLM(list(REPLIES))


def empty_plan():
    return ScriptedLLM([json.dumps({"tasks": []})] * 10)
