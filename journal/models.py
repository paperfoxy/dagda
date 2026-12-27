from __future__ import annotations

from django.conf import settings
from django.db import models
from django.urls import reverse
from django.utils import timezone


class Entry(models.Model):
    """Something you typed. Kept forever; tracker records point back to it."""

    class Source(models.TextChoices):
        WEB = "web", "Web"
        API = "api", "API"  # free text from a device, read by brigit like the log box
        QUICK = "quick", "Quick action"  # a device's fixed action; no LLM, text is a label
        WATCH = "watch", "From the watch"  # a watch gym session nothing was logged for
        CALENDAR = "calendar", "From your calendar"  # an event that came in with no kind
        RECEIPT = "receipt", "Receipt"  # pasted receipt text (Stock, Phase 8.3)
        SHOP = "shop", "Shop"  # a Finish shop with no receipt (Stock, Phase 8.5)

    text = models.TextField()
    source = models.CharField(max_length=16, choices=Source.choices, default=Source.WEB)
    device = models.ForeignKey(
        "devices.Device",
        null=True,
        blank=True,
        related_name="entries",
        on_delete=models.SET_NULL,
        help_text="The device that sent it, for API entries and quick actions.",
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL
    )
    created_at = models.DateTimeField(auto_now_add=True)
    undone_at = models.DateTimeField(
        null=True, blank=True, help_text="When what it added was removed again."
    )
    cancelled_at = models.DateTimeField(
        null=True, blank=True, help_text="When it was cancelled while Dagda worked on it."
    )
    # Notes brigit was given for this entry (agent.notes), shown on the entry page.
    notes_used = models.ManyToManyField("Note", blank=True, related_name="used_by")

    class Meta:
        ordering = ["-created_at", "-id"]
        verbose_name_plural = "entries"

    def __str__(self) -> str:
        return self.text[:60]

    def get_absolute_url(self) -> str:
        return reverse("entry_detail", args=[self.pk])

    ACTIVE_STATUSES = ("queued", "analysing", "processing")
    STATUS_LABELS = {"needs_input": "needs input"}

    @property
    def status(self) -> str:
        """Overall state, worked out from the entry's jobs.

        queued: nothing of it is running yet (waiting to be split up, or every task
        still waiting its turn). analysing: being split up. processing: one of its
        tasks is running right now. Then done, partial, failed or needs_input.
        undone: what it added was removed. cancelled: stopped part way.
        """
        if self.cancelled_at is not None:
            return "cancelled"
        if self.undone_at is not None:
            return "undone"
        jobs = list(self.jobs.all())  # uses the prefetch cache when there is one
        if not jobs:
            return "done"
        analyse = [j for j in jobs if j.kind == Job.Kind.ANALYSE]
        tasks = [j for j in jobs if j.kind == Job.Kind.TASK]
        if any(j.status == Job.Status.RUNNING for j in analyse):
            return "analysing"
        if any(j.status == Job.Status.QUEUED for j in analyse):
            return "queued"
        if any(j.status == Job.Status.RUNNING for j in tasks):
            return "processing"
        # Only a running task makes an entry "processing" (Ben, 9 Dec): tasks that are
        # all still waiting their turn leave it queued.
        if any(j.status == Job.Status.QUEUED for j in tasks):
            return "queued"
        if any(j.is_whole for j in tasks):
            # One task holds everything, so picking its trackers isn't "part" of it done.
            jobs = tasks
        statuses = {j.status for j in jobs} - {Job.Status.CANCELLED}
        if not statuses:
            return "done"
        # A task waiting for an answer comes before tasks blocked behind it.
        if Job.Status.NEEDS_INPUT in statuses:
            return "needs_input"
        if Job.Status.BLOCKED in statuses:
            return "queued"
        if statuses & {Job.Status.FAILED, Job.Status.SKIPPED}:
            return "failed" if statuses <= {Job.Status.FAILED, Job.Status.SKIPPED} else "partial"
        return "done"

    @property
    def status_label(self) -> str:
        status = self.status
        return self.STATUS_LABELS.get(status, status)

    @property
    def is_active(self) -> bool:
        return self.status in self.ACTIVE_STATUSES

    @property
    def can_cancel(self) -> bool:
        """Still being worked on, or waiting on an answer: Cancel stops it."""
        return self.status in (*self.ACTIVE_STATUSES, "needs_input")


class Memory(models.Model):
    """How brigit sums up the conversation so far, in its own words. It writes a new version each
    time it condenses the conversation (agent.conversation), and the person can edit it. The
    newest is the one in use; the others are kept to go back to."""

    class Source(models.TextChoices):
        BRIGIT = "brigit", "brigit"
        YOU = "you", "You"

    text = models.TextField(blank=True)
    source = models.CharField(max_length=8, choices=Source.choices, default=Source.BRIGIT)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-id"]
        verbose_name_plural = "memories"

    def __str__(self) -> str:
        return f"{self.get_source_display()}, {self.created_at:%d %b %H:%M}"


class Conversation(models.Model):
    """A running conversation with brigit (agent.conversation). Messages are only ever added
    at the end: brigit remembers what it has read as long as nothing in it changes."""

    started_at = models.DateTimeField()
    last_at = models.DateTimeField(help_text="When the last message joined it.")
    ended_at = models.DateTimeField(null=True, blank=True, db_index=True)
    messages = models.JSONField(default=list)
    trackers = models.JSONField(default=list)
    tools = models.JSONField(default=list)
    # What brigit was last told, so only changes are said: each tracker's facts, and the
    # records of each entry in the conversation ({"134": ["Meals: Dinner..."]}), and the
    # rules they agreed to (agent.rules).
    facts = models.JSONField(default=dict, blank=True)
    told = models.JSONField(default=dict, blank=True)
    rules = models.JSONField(default=dict, blank=True)
    memory = models.ForeignKey(Memory, null=True, blank=True, on_delete=models.SET_NULL)
    tokens = models.PositiveIntegerField(default=0)
    turns = models.PositiveIntegerField(default=0)
    warm = models.BooleanField(default=False, help_text="brigit has read its start.")

    class Meta:
        ordering = ["-id"]

    def __str__(self) -> str:
        return f"Conversation from {self.started_at:%d %b %H:%M} ({self.turns} turns)"


class Upkeep(models.Model):
    """What brigit does without being asked (agent.conversation): priming (reading the
    conversation before it is needed) and condensing it. Kept so the header, the bell's
    Entries tab and History can show it (Ben, 26 Dec: "brigit being busy should always be
    visible")."""

    class Kind(models.TextChoices):
        PRIME = "prime", "Priming"
        CONDENSE = "condense", "Condensing"

    class State(models.TextChoices):
        RUNNING = "running", "Running"
        DONE = "done", "Done"
        STOPPED = "stopped", "Stopped"  # cancelled, or brigit or Dagda restarted
        FAILED = "failed", "Failed"

    TITLES = {
        ("prime", "running"): "brigit is priming",
        ("prime", "done"): "brigit finished priming",
        ("prime", "stopped"): "brigit started priming",
        ("prime", "failed"): "brigit tried to prime",
        ("condense", "running"): "brigit is condensing your conversation",
        ("condense", "done"): "brigit condensed your conversation",
        ("condense", "stopped"): "brigit started condensing your conversation",
        ("condense", "failed"): "brigit tried to condense your conversation",
    }

    kind = models.CharField(max_length=10, choices=Kind.choices)
    state = models.CharField(
        max_length=10, choices=State.choices, default=State.RUNNING, db_index=True
    )
    conversation = models.ForeignKey(
        Conversation, null=True, blank=True, related_name="upkeep", on_delete=models.SET_NULL
    )
    started_at = models.DateTimeField()
    finished_at = models.DateTimeField(null=True, blank=True)
    note = models.CharField(max_length=200, blank=True)

    class Meta:
        ordering = ["-id"]
        verbose_name_plural = "upkeep"

    def __str__(self) -> str:
        return f"{self.get_kind_display()} {self.started_at:%d %b %H:%M} ({self.state})"

    @property
    def title(self) -> str:
        return self.TITLES[(self.kind, self.state)]

    @property
    def icon(self) -> str:
        return "book-open-text" if self.kind == self.Kind.PRIME else "notebook"


class Job(models.Model):
    """One unit of LLM work: analysing an entry, or one task split out of it."""

    class Kind(models.TextChoices):
        ANALYSE = "analyse", "Analyse"
        TASK = "task", "Task"

    class Mode(models.TextChoices):
        CHANGE = "change", "Change"
        ASK = "ask", "Ask"

    class Status(models.TextChoices):
        BLOCKED = "blocked", "Blocked"
        QUEUED = "queued", "Queued"
        RUNNING = "running", "Running"
        NEEDS_INPUT = "needs_input", "Needs input"
        DONE = "done", "Done"
        FAILED = "failed", "Failed"
        SKIPPED = "skipped", "Skipped"
        CANCELLED = "cancelled", "Cancelled"

    entry = models.ForeignKey(Entry, related_name="jobs", on_delete=models.CASCADE)
    kind = models.CharField(max_length=16, choices=Kind.choices)
    parent = models.ForeignKey(
        "self", null=True, blank=True, related_name="children", on_delete=models.CASCADE
    )
    tracker = models.CharField(max_length=32, blank=True)
    # One brigit for the whole message (agent.whole): `tracker` is blank and these are the
    # trackers whose tools it has.
    trackers = models.JSONField(default=list, blank=True)
    # Set when it is part of a running conversation. `trackers` are then the ones it used,
    # and `messages` its own part of it since the last question.
    conversation = models.ForeignKey(
        Conversation, null=True, blank=True, related_name="jobs", on_delete=models.SET_NULL
    )
    mode = models.CharField(max_length=8, choices=Mode.choices, blank=True)
    instruction = models.TextField(blank=True)
    plan_ref = models.PositiveIntegerField(null=True, blank=True)  # the task's id in the plan
    depends_on = models.ManyToManyField(
        "self", symmetrical=False, related_name="dependents", blank=True
    )

    status = models.CharField(
        max_length=16, choices=Status.choices, default=Status.QUEUED, db_index=True
    )
    attempts = models.PositiveSmallIntegerField(default=0)
    max_attempts = models.PositiveSmallIntegerField(default=3)
    available_at = models.DateTimeField(null=True, blank=True)  # not before (backoff)
    locked_until = models.DateTimeField(null=True, blank=True)
    worker = models.CharField(max_length=64, blank=True)

    messages = models.JSONField(default=list, blank=True)
    result = models.TextField(blank=True)
    error = models.TextField(blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    # Set when the person stops this task (or cancels its entry) while brigit runs it:
    # the worker sees it within a second and hangs up (agent.llm.CancelWatch).
    cancelled_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["id"]
        indexes = [models.Index(fields=["status", "available_at"])]

    def __str__(self) -> str:
        label = self.instruction or self.entry.text
        return f"{self.kind} #{self.pk} [{self.status}] {label[:40]}"

    @property
    def is_whole(self) -> bool:
        """A task that handles the whole message, with several trackers' tools."""
        return self.kind == self.Kind.TASK and not self.tracker

    @property
    def is_finished(self) -> bool:
        return self.status in {
            self.Status.DONE,
            self.Status.FAILED,
            self.Status.SKIPPED,
            self.Status.CANCELLED,
        }

    @property
    def can_restart(self) -> bool:
        """A task the person stopped (not one cancelled with its whole entry)."""
        return (
            self.kind == self.Kind.TASK
            and self.status == self.Status.CANCELLED
            and self.entry.cancelled_at is None
            and self.entry.undone_at is None
        )

    @property
    def can_stop(self) -> bool:
        """A task that hasn't finished and isn't already being stopped."""
        return not self.is_finished and self.cancelled_at is None


class Clarification(models.Model):
    """A question a task asked the person (the ask_user tool). The task waits in
    needs_input until it is answered or dismissed."""

    class Status(models.TextChoices):
        OPEN = "open", "Open"
        ANSWERED = "answered", "Answered"
        DISMISSED = "dismissed", "Dismissed"

    job = models.ForeignKey(Job, related_name="clarifications", on_delete=models.CASCADE)
    question = models.TextField()
    choices = models.JSONField(default=list, blank=True)
    tool_call_id = models.CharField(max_length=120)
    status = models.CharField(
        max_length=16, choices=Status.choices, default=Status.OPEN, db_index=True
    )
    answer = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    answered_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["id"]

    def __str__(self) -> str:
        return f"{self.question[:60]} [{self.status}]"

    @property
    def entry(self) -> Entry:
        return self.job.entry


class Revision(models.Model):
    """How a record looked before an entry changed or deleted it (Q4, review 5), so
    undoing the entry (or stopping the task) puts it back. One per record per entry:
    the first, so it holds the state from before the entry touched it."""

    entry = models.ForeignKey(Entry, on_delete=models.CASCADE, related_name="revisions")
    job = models.ForeignKey(
        "Job", null=True, blank=True, on_delete=models.SET_NULL, related_name="revisions"
    )
    tracker = models.CharField(max_length=32, blank=True)
    model = models.CharField(max_length=100, help_text='"app_label.model"')
    object_pk = models.CharField(max_length=64)
    data = models.TextField(help_text="The record as Django's JSON serializer wrote it")
    label = models.CharField(max_length=300, blank=True, help_text="Shown on the entry")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["id"]
        constraints = [
            models.UniqueConstraint(
                fields=["entry", "model", "object_pk"], name="one_revision_per_record"
            )
        ]

    def __str__(self) -> str:
        return f"{self.model} {self.object_pk} before entry {self.entry_id}"


class Note(models.Model):
    """Something brigit learned from an answer: what a word or phrase means to the person
    ("the bike" = the stationary bike at the gym), so the same question isn't asked twice.
    Matched against new entries in Python (agent.notes); only matching notes reach brigit."""

    class Source(models.TextChoices):
        BRIGIT = "brigit", "brigit"
        YOU = "you", "You"

    phrase = models.CharField(max_length=60, help_text='Words as typed, e.g. "the bike"')
    meaning = models.CharField(max_length=200)
    # A tracker's slug, or blank for any tracker (read when splitting an entry up).
    tracker = models.CharField(max_length=32, blank=True)
    source = models.CharField(max_length=8, choices=Source.choices, default=Source.BRIGIT)
    learned_from = models.ForeignKey(
        Entry, null=True, blank=True, related_name="notes_taught", on_delete=models.SET_NULL
    )
    question = models.TextField(blank=True, help_text="The question it answered, if any.")
    answer = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["phrase", "tracker"]

    def __str__(self) -> str:
        return f"{self.phrase} = {self.meaning}"

    def get_absolute_url(self) -> str:
        return reverse("notes") + f"#note-{self.pk}"

    @property
    def tracker_name(self) -> str:
        from agent.registry import registry

        tracker = registry.get(self.tracker) if self.tracker else None
        return tracker.name if tracker else (self.tracker or "Any")

    def line(self) -> str:
        """One line for brigit: '"the bike": the stationary bike at the gym (exercise)'."""
        where = f" ({self.tracker})" if self.tracker else ""
        return f'- "{self.phrase}": {self.meaning}{where}'


class Rule(models.Model):
    """How to handle their messages, on top of brigit's own rules (agent.rules). brigit can
    suggest one; it only counts once they agree. One they turned down is kept, so it isn't
    suggested again."""

    class State(models.TextChoices):
        SUGGESTED = "suggested", "Suggested"
        ON = "on", "On"
        DECLINED = "declined", "Turned down"

    class Source(models.TextChoices):
        BRIGIT = "brigit", "brigit"
        YOU = "you", "You"

    text = models.CharField(max_length=300)
    why = models.CharField(max_length=300, blank=True, help_text="Why brigit suggested it.")
    state = models.CharField(
        max_length=10, choices=State.choices, default=State.SUGGESTED, db_index=True
    )
    source = models.CharField(max_length=8, choices=Source.choices, default=Source.BRIGIT)
    entry = models.ForeignKey(
        Entry, null=True, blank=True, related_name="rules_suggested", on_delete=models.SET_NULL
    )
    created_at = models.DateTimeField(auto_now_add=True)
    decided_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["id"]

    def __str__(self) -> str:
        return f"{self.text[:60]} [{self.state}]"

    @property
    def card(self) -> int:
        """Its number in the bell, below zero so that no question has the same one."""
        return -self.pk

    def decide(self, yes: bool) -> None:
        """Their answer to a suggestion."""
        if self.state != self.State.SUGGESTED:
            raise ValueError("You already answered this one.")
        self.state = self.State.ON if yes else self.State.DECLINED
        self.decided_at = timezone.now()
        self.save()


class ToolCallLog(models.Model):
    job = models.ForeignKey(Job, related_name="tool_calls", on_delete=models.CASCADE)
    tool = models.CharField(max_length=80)
    arguments = models.JSONField(default=dict, blank=True)
    ok = models.BooleanField()
    message = models.TextField(blank=True)
    duration_ms = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["id"]

    def __str__(self) -> str:
        return f"{self.tool} ({'ok' if self.ok else 'error'})"


class LLMCallLog(models.Model):
    """One request to the LLM and everything it sent back, for debugging prompts."""

    job = models.ForeignKey(Job, related_name="llm_calls", on_delete=models.CASCADE)
    kind = models.CharField(max_length=16)  # chat or structured
    request = models.JSONField(default=dict, blank=True)
    response = models.JSONField(null=True, blank=True)
    content = models.TextField(blank=True)
    reasoning = models.TextField(blank=True)
    tool_calls = models.JSONField(default=list, blank=True)
    error = models.TextField(blank=True)
    prompt_tokens = models.PositiveIntegerField(null=True, blank=True)
    completion_tokens = models.PositiveIntegerField(null=True, blank=True)
    duration_ms = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["id"]
        verbose_name = "LLM call"

    def __str__(self) -> str:
        return f"{self.kind} for job {self.job_id} ({'error' if self.error else 'ok'})"


class Profile(models.Model):
    """Personal settings: height, theme, when the day starts. Goals live in the goals app
    and body weight in the weight tracker's weigh-ins."""

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL, related_name="profile", on_delete=models.CASCADE
    )
    height_cm = models.FloatField(null=True, blank=True, help_text="For BMI on weigh-ins.")
    # Goals (kcal, macros, steps, water, sleep, gym visits...) moved to the goals app
    # in Phase 9 (0.9.1): trackers/goals.
    theme = models.CharField(
        max_length=32, blank=True, help_text="How Dagda looks; see dagda/themes.py."
    )
    day_starts_late = models.BooleanField(
        default=True,
        help_text="The day runs 05:00 to 05:00, so late-night food counts to the day "
        "before. Off: midnight to midnight. See dagda/days.py.",
    )
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self) -> str:
        return f"Profile of {self.user}"

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)
        from dagda import days

        days.forget()


def _targets(keys: dict[str, str], day) -> dict:
    from trackers.goals.services import target

    return {name: round(target(key, day) or 0) for name, key in keys.items()}


def nutrition_targets(user=None, day=None) -> dict[str, int]:
    """The day's nutrition goals (today by default), from the goals app."""
    return _targets({"kcal": "kcal", "protein": "protein", "carbs": "carbs", "fat": "fat"}, day)


def activity_goals(user=None, day=None) -> dict[str, int]:
    """Activity goals: steps, active minutes and kcal burned a day, gym visits a week,
    as they held on a day (today by default), from the goals app."""
    return _targets(
        {"steps": "steps", "active": "active_min", "kcal": "kcal_burned", "gym": "gym_visits"},
        day,
    )


def water_goal_ml(user=None, day=None) -> int:
    """Daily water goal in ml on a day (today by default), from the goals app."""
    return _targets({"water": "water"}, day)["water"]


def sleep_goal_h(user=None, day=None) -> float:
    """Hours of sleep a night on a day (today by default), from the goals app."""
    from trackers.goals.services import target

    return target("sleep", day) or 8


def body_weight_kg(user=None) -> float | None:
    """Body weight for calorie estimates: the latest weigh-in (Phase 6; the weight
    tracker), or None when nobody has weighed in yet."""
    from trackers.weight.services import latest

    weigh_in = latest(user)
    return weigh_in.weight_kg if weigh_in else None


class Alert(models.Model):
    """A line in the bell drawer's Alerts tab: a confirmation from the site ("Meal saved."),
    or something the worker wants you to know (a task that failed)."""

    class Level(models.TextChoices):
        OK = "ok", "OK"
        ERROR = "error", "Error"

    class Push(models.TextChoices):
        """Whether it also went to the phone through ntfy (Phase 5)."""

        NONE = "", "In-app only"
        PENDING = "pending", "Waiting to send"
        HELD = "held", "Held for quiet hours"
        SENT = "sent", "Sent"
        CAPPED = "capped", "Over the daily cap"
        FAILED = "failed", "Failed to send"

    text = models.CharField(max_length=300)
    level = models.CharField(max_length=8, choices=Level.choices, default=Level.OK)
    url = models.CharField(max_length=200, blank=True)
    read = models.BooleanField(default=False, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)
    # Set for alerts of a declared type (alerts.registry), e.g. "dagda.task_failed".
    kind = models.CharField(max_length=64, blank=True, db_index=True)
    dedupe = models.CharField(max_length=80, blank=True)
    push = models.CharField(max_length=8, choices=Push.choices, blank=True, default="")
    # False for a push that repeats something the bell already shows elsewhere (a question
    # is in the Questions tab), so it isn't listed twice.
    in_bell = models.BooleanField(default=True)

    class Meta:
        ordering = ["-created_at", "-id"]

    def __str__(self) -> str:
        return self.text

    @property
    def note_id(self) -> int | None:
        """The note a "brigit learned" alert is about, for its Forget key."""
        from agent.notes import ALERT_KIND

        if self.kind != ALERT_KIND or not self.dedupe.startswith("note:"):
            return None
        part = self.dedupe.split(":")[1]
        return int(part) if part.isdigit() else None

    @classmethod
    def bell(cls):
        """The alerts the bell drawer's Alerts tab lists and counts."""
        return cls.objects.filter(in_bell=True)
