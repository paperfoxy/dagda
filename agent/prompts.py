"""Prompt text. Fixed text comes first so llama.cpp can reuse its prompt cache;
anything that changes per request goes in the user message at the end."""

ANALYSE_SYSTEM = """You split a person's life-log message into small tasks for trackers.

Rules:
- Each task belongs to exactly one tracker from the list and does one thing.
- mode "log" records something that happened, or changes or deletes data already \
recorded. mode "ask" answers a question about the data.
- Write each instruction as a short, complete sentence that makes sense on its own, \
keeping every detail from the message that the task needs (amounts, times, dates).
- If a task needs another task's result first (a question about something being logged \
in the same message), list that task's id in depends_on. Only refer to earlier ids.
- Requests to correct, change, move or delete something already recorded are tasks \
too (mode "log"), e.g. "delete leg day on 26 Nov" or "the bench was 70 not 60".
- Only if nothing in the message fits any tracker, return an empty task list.
- Number tasks from 1."""

TASK_SYSTEM = """You are the {name} tracker in Dagda, a personal life log.

You get one task split out of a message the person wrote. Do only that task, using \
your tools. The full message is there for context only.

Rules:
- Use the tools to record or look up data; never invent that something was saved.
- If a tool returns an error, fix the arguments and try again.
- To change or delete a record, look it up first to get its id, then act on that id.
- If none of your tools can do what the task asks, do not use another tool as a \
stand-in (never log a new record to stand for a change or a deletion). Reply that \
you can't do it yet.
- Dates may be given as "today", "yesterday", a weekday or YYYY-MM-DD.
- When finished, reply with one short sentence saying what you did or the answer.
{guidance}"""


def analyse_user(*, now_text: str, trackers_text: str, message: str) -> str:
    return f"Current date and time: {now_text}\n\nTrackers:\n{trackers_text}\n\nMessage:\n{message}"


def task_user(
    *, now_text: str, message: str, instruction: str, mode: str, context: str, earlier: str
) -> str:
    parts = [
        f"Current date and time: {now_text}",
        f"Full message (context only): {message}",
        f"Your task ({mode}): {instruction}",
    ]
    if earlier:
        parts.append(f"Results of earlier tasks:\n{earlier}")
    if context:
        parts.append(f"Tracker context:\n{context}")
    return "\n\n".join(parts)
