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


def _made_gone(obj: models.Model) -> bool:
    """Whether the entry that made this record has itself been undone or read again since.
    That removed the record, so undoing a later change to it must not bring it back."""
    from journal.models import Entry, Job

    job, entry = getattr(obj, "source_job_id", None), getattr(obj, "source_entry_id", None)
    if job is not None and not Job.objects.filter(pk=job).exists():
        return True
    return entry is not None and Entry.objects.filter(pk=entry, undone_at__isnull=False).exists()


def _links_ok(obj: models.Model) -> bool:
    """Clear links to rows that are gone (a task, once its entry is read again). False if
    the record can't be without one, like an item whose meal is gone."""
    for field in obj._meta.concrete_fields:
        if not isinstance(field, models.ForeignKey):
            continue
        value = getattr(obj, field.attname)
        target = field.remote_field.model._base_manager
        if value is None or target.filter(**{field.target_field.name: value}).exists():
            continue
        if not field.null:
            return False
        setattr(obj, field.attname, None)
    return True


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
            if (now is None and _made_gone(obj)) or not _links_ok(obj):
                continue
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
