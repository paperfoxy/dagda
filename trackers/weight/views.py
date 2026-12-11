from datetime import timedelta

from django.shortcuts import render
from django.urls import reverse

from agent.registry import registry
from dagda import days
from journal.models import sleep_goal_h, water_goal_ml
from trackers.activity import page as out_page
from trackers.weight import body


def _on(slug: str) -> bool:
    return registry.get(slug) in registry.enabled()


def body_page(request):
    """The Body page: weight and body composition, sleep, water and steps for a week."""
    today = days.today()
    week = out_page.parse_week(request.GET.get("week", ""), today)
    profile = body.profile()
    this_week = out_page.week_start(today)
    strip = []
    for i in range(-3, 4):
        start = week + timedelta(weeks=i)
        strip.append(
            {
                "start": start,
                "end": start + timedelta(days=6),
                "num": start.isocalendar()[1],
                "selected": i == 0,
                "today": start == this_week,
                "filled": start <= this_week,
                "url": reverse("body") + f"?week={start.isoformat()}",
            }
        )
    from trackers.goals.page import weight_card

    goal = weight_card(today)
    wt = body.weight(
        today, profile.height_cm if profile else None, goal["goal"].target if goal else None
    )
    context = {
        "week": week,
        "week_end": week + timedelta(days=6),
        "is_this_week": week == this_week,
        "strip": strip,
        "show": {s: _on(s) for s in ("weight", "sleep", "water", "steps")},
        "weight": wt,
        "goal": goal,
        "comp": [("fat", "Fat", wt["fat"]), ("muscle", "Muscle", wt["muscle"])],
        "sleep": body.sleep(week, today, sleep_goal_h(day=today)),
        "water": body.water(week, today, water_goal_ml(day=today)),
        "steps": out_page.week_steps(week, today),
    }
    return render(request, "weight/body.html", context)
