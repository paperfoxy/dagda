from django import forms
from django.contrib import messages
from django.shortcuts import redirect, render

from trackers.weight.importer import import_weigh_ins

SESSION_KEY = "weigh_in_import"
MAX_UPLOAD = 2 * 1024 * 1024


class WeighInImportForm(forms.Form):
    csv_file = forms.FileField(label="Weigh-ins CSV")


def weigh_in_import(request):
    """Two steps like the Strong import: check the file (a dry run), then import it."""
    if request.method == "POST" and request.POST.get("action") == "confirm":
        text = request.session.pop(SESSION_KEY, None)
        if not text:
            messages.error(request, "Nothing to import. Upload the file again.")
            return redirect("weight:import")
        report = import_weigh_ins(text, user=request.user)
        messages.success(request, f"Imported {report.summary}.")
        return redirect("settings")

    form = WeighInImportForm(request.POST or None, request.FILES or None)
    report = None
    if request.method == "POST" and form.is_valid():
        upload = form.cleaned_data["csv_file"]
        if upload.size > MAX_UPLOAD:
            form.add_error("csv_file", "That file is larger than 2 MB.")
        else:
            text = upload.read().decode("utf-8-sig", errors="replace")
            try:
                report = import_weigh_ins(text, user=request.user, dry_run=True)
            except ValueError as exc:
                form.add_error("csv_file", str(exc))
            else:
                request.session[SESSION_KEY] = text
    return render(request, "weight/import.html", {"form": form, "report": report})
