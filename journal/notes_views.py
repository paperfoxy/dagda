"""What brigit knows (Ben, 7 Dec): the notes brigit learned from answers, to read, edit,
forget, or add by hand. See agent.notes."""

from __future__ import annotations

import re

from django import forms
from django.conf import settings
from django.contrib import messages
from django.db.models import Count, Max
from django.http import HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_http_methods

from agent import conversation
from agent import notes as notebook
from agent.registry import registry
from dagda.security import safe_next
from journal.models import Entry, Memory, Note, Rule


def _tracker_choices() -> list[tuple[str, str]]:
    return [("", "Any tracker"), *((t.slug, t.name) for t in registry.enabled())]


class NoteForm(forms.ModelForm):
    tracker = forms.ChoiceField(required=False, choices=())

    class Meta:
        model = Note
        fields = ["phrase", "meaning", "tracker"]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        choices = _tracker_choices()
        current = self.instance.tracker if self.instance.pk else ""
        if current and current not in dict(choices):  # a tracker since turned off
            choices.append((current, current))
        self.fields["tracker"].choices = choices

    def clean_phrase(self):
        phrase = " ".join(self.cleaned_data["phrase"].split())
        if not notebook.words(phrase):
            raise forms.ValidationError("Type the words brigit should look for.")
        return phrase

    def clean_meaning(self):
        return " ".join(self.cleaned_data["meaning"].split())

    def clean(self):
        data = super().clean()
        phrase, tracker = data.get("phrase"), data.get("tracker", "")
        if phrase:
            key = notebook.normalise(phrase)
            for other in Note.objects.filter(tracker=tracker).exclude(pk=self.instance.pk):
                if notebook.normalise(other.phrase) == key:
                    raise forms.ValidationError(
                        f"There's already a note for “{other.phrase}”. Edit that one instead."
                    )
        return data


_FROM = re.compile(r"\s*\((#\d+(?:,? (?:and )?#\d+)*)\)\.?\s*$")
MAX_VERSIONS = 30
SEGMENTS = 40  # on the bar that shows how full the context is


def _context() -> dict | None:
    """brigit's context as a bar: what it starts with, then what your messages added."""
    use = conversation.usage()
    if use is None:
        return None
    each = use["limit"] / SEGMENTS
    segs = [
        "" if i * each >= use["used"] else "is-start" if i * each < use["opening"] else "on"
        for i in range(SEGMENTS)
    ]
    return use | {"segs": segs, "mark": round(100 * use["condense_at"] / use["limit"], 1)}


def _memory_lines(text: str) -> list[dict]:
    """What brigit knows, line by line, with the entries each line came from."""
    lines = []
    for raw in filter(None, map(str.strip, text.splitlines())):
        found = _FROM.search(raw)
        words = raw[: found.start()] if found else raw
        point = words.startswith(("- ", "* "))
        if words.strip("#*: ").casefold() in (
            "about them",
            "notes",
        ):  # the card's own heading says it
            continue
        lines.append(
            {
                "text": words[2:] if point else words.strip("#*: "),
                "point": point,
                "head": not point and (words.startswith("#") or words.rstrip("* ").endswith(":")),
                "entries": [int(n) for n in re.findall(r"\d+", found.group(1))] if found else [],
            }
        )
    numbers = [n for line in lines for n in line["entries"]]
    known = set(Entry.objects.filter(pk__in=numbers).values_list("pk", flat=True))
    for line in lines:
        line["entries"] = [n for n in line["entries"] if n in known]
    return lines


@require_http_methods(["GET", "POST"])
def memory_edit(request: HttpRequest) -> HttpResponse:
    """What brigit knows from the conversation: edit it, or go back to an earlier version.
    Saving always adds a version, so nothing is lost."""
    now = Memory.objects.first()
    if request.method == "POST":
        text = "\n".join(s.rstrip() for s in request.POST.get("text", "").splitlines()).strip()
        if text != (now.text.strip() if now else ""):
            Memory.objects.create(text=text, source=Memory.Source.YOU)
            messages.success(request, "Saved. brigit is told before your next entry.")
        return redirect("notes")
    versions = list(Memory.objects.all()[:MAX_VERSIONS])
    wanted = request.GET.get("v", "")
    shown = next((v for v in versions if str(v.pk) == wanted), now)
    context = {"shown": shown, "now": now, "versions": versions}
    return render(request, "journal/memory_edit.html", context)


def _with_use(notes):
    return notes.annotate(uses=Count("used_by"), last_used=Max("used_by__created_at"))


@require_http_methods(["GET", "POST"])
def note_list(request: HttpRequest) -> HttpResponse:
    form = NoteForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        note = form.save(commit=False)
        note.source = Note.Source.YOU
        note.save()
        messages.success(request, f"brigit will remember “{note.phrase}”.")
        return redirect("notes")
    sort = request.GET.get("s", "az")
    notes = _with_use(Note.objects.select_related("learned_from"))
    if sort == "new":
        notes = notes.order_by("-created_at", "-id")
    elif sort == "used":
        notes = notes.order_by("-uses", "phrase")
    memory = Memory.objects.first()
    uses_rules = settings.LLM_WHOLE_MESSAGE or settings.LLM_CONVERSATION
    return render(
        request,
        "journal/notes.html",
        {
            "notes": list(notes),
            "form": form,
            "sort": sort,
            "count": Note.objects.count(),
            "memory": memory,
            "context": _context(),
            "memory_lines": _memory_lines(memory.text) if memory else [],
            "rules": Rule.objects.exclude(state=Rule.State.DECLINED).order_by("-state", "pk"),
            "declined": Rule.objects.filter(state=Rule.State.DECLINED),
            "show_rules": uses_rules or Rule.objects.exists(),
            "show_memory": settings.LLM_CONVERSATION or memory is not None,
        },
    )


@require_http_methods(["GET", "POST"])
def note_edit(request: HttpRequest, pk: int) -> HttpResponse:
    note = get_object_or_404(_with_use(Note.objects.select_related("learned_from")), pk=pk)
    form = NoteForm(request.POST or None, instance=note)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, f"Note saved: “{note.phrase}”.")
        return redirect("notes")
    recent = note.used_by.order_by("-created_at")[:5]
    return render(request, "journal/note_edit.html", {"note": note, "form": form, "recent": recent})


@require_http_methods(["POST"])
def note_forget(request: HttpRequest, pk: int) -> HttpResponse:
    note = get_object_or_404(Note, pk=pk)
    phrase = note.phrase
    notebook.forget_alerts(note.pk)
    note.delete()
    messages.success(request, f"brigit forgot “{phrase}”.")
    return redirect(safe_next(request, request.POST.get("next") or "") or "notes")


# --- rules (Ben, 27 Dec): brigit suggests one, or you add one by hand. See agent.rules ----


class RuleForm(forms.ModelForm):
    class Meta:
        model = Rule
        fields = ["text"]

    def clean_text(self):
        text = " ".join(self.cleaned_data["text"].split())
        key = notebook.normalise(text)
        for other in Rule.objects.filter(state=Rule.State.ON).exclude(pk=self.instance.pk):
            if notebook.normalise(other.text) == key:
                raise forms.ValidationError("That is already a rule.")
        return text


def _first_error(form) -> str:
    return next(iter(form.errors.values()))[0]


@require_http_methods(["POST"])
def rule_decide(request: HttpRequest, pk: int) -> HttpResponse:
    """Yes, no, or yes in their own words, to a rule brigit suggested."""
    from journal.views import answer_refused, questions_changed

    rule = get_object_or_404(Rule, pk=pk)
    answer = request.POST.get("answer")
    words = "" if answer else request.POST.get("text", "").strip()
    form = RuleForm({"text": words or rule.text}, instance=rule)
    try:
        if answer == "no":
            rule.decide(False)
        elif answer != "yes" and not words:
            raise ValueError("Say yes or no, or type the rule in your words.")
        elif not form.is_valid():
            raise ValueError(_first_error(form))
        else:
            rule.decide(True)
    except ValueError as exc:
        if request.headers.get("HX-Request"):
            rule.refresh_from_db()
            if rule.state == Rule.State.SUGGESTED:
                return answer_refused(str(exc))
            return questions_changed()
        messages.error(request, str(exc))
    if request.headers.get("HX-Request"):
        return questions_changed()
    return redirect(safe_next(request, request.POST.get("next") or "") or "notes")


@require_http_methods(["POST"])
def rule_add(request: HttpRequest) -> HttpResponse:
    form = RuleForm(request.POST)
    if form.is_valid():
        rule = form.save(commit=False)
        rule.source, rule.state = Rule.Source.YOU, Rule.State.ON
        rule.decided_at = timezone.now()
        rule.save()
        messages.success(request, "Rule added. brigit is told with your next entry.")
    else:
        messages.error(request, _first_error(form))
    return redirect("notes")


@require_http_methods(["GET", "POST"])
def rule_edit(request: HttpRequest, pk: int) -> HttpResponse:
    """Reword a rule. Saving one brigit suggested, or one turned down, also turns it on."""
    rule = get_object_or_404(Rule.objects.select_related("entry"), pk=pk)
    form = RuleForm(request.POST or None, instance=rule)
    if request.method == "POST" and form.is_valid():
        rule = form.save(commit=False)
        if rule.state != Rule.State.ON:
            rule.state, rule.decided_at = Rule.State.ON, timezone.now()
        rule.save()
        messages.success(request, "Rule saved. brigit is told with your next entry.")
        return redirect("notes")
    return render(request, "journal/rule_edit.html", {"rule": rule, "form": form})


@require_http_methods(["POST"])
def rule_remove(request: HttpRequest, pk: int) -> HttpResponse:
    get_object_or_404(Rule, pk=pk).delete()
    messages.success(request, "Rule removed. brigit is told with your next entry.")
    return redirect(safe_next(request, request.POST.get("next") or "") or "notes")
