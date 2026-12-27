from django.contrib import messages
from django.http import HttpRequest, HttpResponse
from django.shortcuts import redirect
from django.views.decorators.http import require_POST

from alerts import service


@require_POST
def send_test(request: HttpRequest) -> HttpResponse:
    """The "Send a test" key: one push now, past quiet hours and the cap."""
    if not service.ntfy_ready():
        messages.error(request, "ntfy isn't set up yet: add NTFY_URL and NTFY_TOPIC to .env.")
    else:
        log = service.send(
            "Dagda · Test", "Alerts from Dagda will look like this.", url="/", test=True
        )
        if log.ok:
            messages.success(request, "Test alert sent to ntfy.")
        else:
            messages.error(request, f"The test alert failed: {log.error}")
    return redirect("settings_section", "alerts")
