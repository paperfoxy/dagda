"""The Stock page: a plain list for now (Phase 8.1). Its proper look comes in 8.6."""

from __future__ import annotations

from django.shortcuts import render

from trackers.stock import services
from trackers.stock.models import Move, StockItem


def stock_list(request):
    """Every stock item by shop section, with what's left, the keep-at-least level and
    when it was last bought; then the latest changes."""
    items = list(StockItem.objects.select_related("section").order_by("section__order", "name"))
    have = services.levels(items)
    last_bought = dict(
        Move.objects.filter(kind=Move.Kind.BOUGHT)
        .order_by("item_id", "at")
        .values_list("item_id", "at")
    )
    groups: list[dict] = []
    for item in items:
        left = have.get(item.pk, 0.0)
        row = {
            "item": item,
            "left": services.fmt_short(item, left),
            "left_full": services.fmt_amount(item, left),
            "keep": services.fmt_short(item, item.keep_at_least) if item.keep_at_least else "",
            "low": item.keep_at_least is not None and left < item.keep_at_least,
            "out": left <= 0,
            "bought": last_bought.get(item.pk),
        }
        name = item.section.name if item.section else "Other"
        if not groups or groups[-1]["name"] != name:
            groups.append({"name": name, "rows": []})
        groups[-1]["rows"].append(row)
    moves = [(m, services.describe_move(m)) for m in services.recent_moves(20)]
    return render(
        request,
        "stock/list.html",
        {"groups": groups, "count": len(items), "moves": moves},
    )
