"""What brigit knows (Ben, 7 Dec): the notes brigit learned from answers, to read, edit,
forget, or add by hand. See agent.notes."""

from __future__ import annotations

from django import forms
from django.contrib import messages
from django.db.models import Count, Max
from django.http import HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_http_methods

from agent import notes as notebook
from agent.registry import registry
from dagda.security import safe_next
from journal.models import Note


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
    return render(
        request,
        "journal/notes.html",
        {"notes": list(notes), "form": form, "sort": sort, "count": Note.objects.count()},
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
