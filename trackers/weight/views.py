from datetime import timedelta

from django.shortcuts import render
from django.urls import reverse

from dagda import days
from journal.models import activity_goals
from trackers.activity import page as out_page
from trackers.weight import body


def body_page(request):
    """The Body page (MOCK, ?v=a|b)."""
    today = days.today()
    week = out_page.parse_week(request.GET.get("week", ""), today)
    profile = body._profile()
    goal_h = profile.sleep_goal_h if profile else 8
    goal_ml = profile.water_goal_ml if profile else 2500
    variant = request.GET.get("v", "a")
    strip = []
    this_week = out_page.week_start(today)
    for i in range(-3, 4):
        start = week + timedelta(weeks=i)
        strip.append(
            {
                "start": start,
                "end": start + timedelta(days=6),
                "num": start.isocalendar()[1],
                "selected": i == 0,
                "today": start == this_week,
                "filled": start <= today,
                "url": reverse("body") + f"?week={start.isoformat()}&v={variant}",
            }
        )
    wt = body.weight(today)
    return render(
        request,
        "weight/body.html",
        {
            "v": variant,
            "week": week,
            "week_end": week + timedelta(days=6),
            "is_this_week": week == this_week,
            "strip": strip,
            "weight": wt,
            "comp": [("fat", "Fat", wt.get("fat")), ("muscle", "Muscle", wt.get("muscle"))],
            "sleep": body.sleep(week, today, goal_h),
            "water": body.water(week, today, goal_ml),
            "steps": out_page.week_steps(week, today),
            "height": profile.height_cm if profile else None,
            "step_goal": activity_goals()["steps"],
        },
    )
