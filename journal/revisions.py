"""Undo for changes (Q4, review 5). A tool that changes or deletes a record that was
already there calls keep() first; undoing the entry, re-running it or stopping the task
puts those records back as they were, after the records the entry added are removed.

What a later entry changed in the same record is overwritten by the restore: the record
goes back to how it was before this entry, like undoing in order would.
"""

from __future__ import annotations

from collections.abc import Iterable

from django.apps import apps
from django.core import serializers
from django.db import models


def _flat(things) -> Iterable[models.Model]:
    for t in things:
        if t is None:
            continue
        if isinstance(t, models.Model):
            yield t
        else:  # a queryset or list
            yield from _flat(t)


def _made_by(obj: models.Model, entry) -> bool:
    """Whether this entry made the record (then undo removes it; nothing to restore):
    it says so, or it was made after the entry's current run began."""
    if getattr(obj, "source_entry_id", None) == entry.pk:
        return True
    made = getattr(obj, "created_at", None)
    if made is None:
        return False
    began = entry.jobs.aggregate(m=models.Min("started_at"))["m"]
    return began is not None and made >= began


def keep(ctx, *things, label: str = "") -> None:
    """Save how these records look now, before the tool changes them. `label` (on the
    first record) is what the entry page lists, e.g. "Moved Dentist, Tue 08 Dec 15:00"."""
    from journal.models import Revision

    entry = getattr(ctx, "entry", None)
    if entry is None or not entry.pk:
        return
    job = getattr(ctx, "job", None)
    for n, obj in enumerate(_flat(things)):
        if obj.pk is None or _made_by(obj, entry):
            continue
        model = obj._meta.label_lower
        if Revision.objects.filter(entry=entry, model=model, object_pk=str(obj.pk)).exists():
            continue
        Revision.objects.create(
            entry=entry,
            job=job if job is not None and job.pk else None,
            tracker=getattr(ctx, "slug", "") or (job.tracker if job is not None else ""),
            model=model,
            object_pk=str(obj.pk),
            data=serializers.serialize("json", [obj]),
            label=label[:300] if n == 0 else "",
        )


def made(ctx, *things) -> None:
    """Records a tool made that undoing the entry wouldn't remove by itself (corrected
    sets that keep the entry that first added them): undo deletes them, then puts the
    kept ones back."""
    from journal.models import Revision

    entry = getattr(ctx, "entry", None)
    if entry is None or not entry.pk:
        return
    job = getattr(ctx, "job", None)
    for obj in _flat(things):
        Revision.objects.get_or_create(
            entry=entry,
            model=obj._meta.label_lower,
            object_pk=str(obj.pk),
            defaults={
                "job": job if job is not None and job.pk else None,
                "tracker": getattr(ctx, "slug", "") or (job.tracker if job is not None else ""),
                "data": "",
            },
        )


def _restore(revisions) -> int:
    """Delete what a tool made that undo wouldn't, then put the kept records back,
    parents first (the order they were kept in)."""
    count = 0
    done = []
    for rev in revisions.filter(data=""):
        deleted, _ = apps.get_model(rev.model).objects.filter(pk=rev.object_pk).delete()
        count += deleted
    for rev in list(revisions.exclude(data="").order_by("id")):
        model = apps.get_model(rev.model)
        for item in serializers.deserialize("json", rev.data, ignorenonexistent=True):
            obj = item.object
            now = model.objects.filter(pk=obj.pk).first()
            # fields that only say what a server has (CalDAV ETags) stay as they are now
            for name in getattr(model, "RESTORE_KEEP", ()):
                if now is not None:
                    setattr(obj, name, getattr(now, name))
            obj.save()  # a plain save, so signals run (a workout claims its watch sessions)
            for name, values in (item.m2m_data or {}).items():
                getattr(obj, name).set(values)
            done.append(obj)
            count += 1
    for obj in done:  # once everything is back: tidy-ups and pushes
        after = getattr(obj, "after_restore", None)
        if after is not None:
            after()
    revisions.delete()
    return count


def undo_entry(entry) -> int:
    return _restore(entry.revisions.all())


def undo_job(job) -> int:
    return _restore(job.revisions.all())


def records(entry) -> dict[str, list[str]]:
    """What the entry changed, per tracker slug, for its page."""
    out: dict[str, list[str]] = {}
    for rev in entry.revisions.exclude(label=""):
        out.setdefault(rev.tracker, []).append(rev.label)
    return out
