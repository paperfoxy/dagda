"""The Stock page: a plain list for now (Phase 8.1). Its proper look comes in 8.6."""

from __future__ import annotations

from django.contrib import messages
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from dagda import days
from trackers.stock import forecast, receipts, services
from trackers.stock.models import Move, Receipt, StockItem


def stock_list(request):
    """Every stock item by shop section, with what's left, the keep-at-least level and
    when it was last bought; then the latest changes."""
    items = list(StockItem.objects.select_related("section").order_by("section__order", "name"))
    have = services.levels(items)
    outlook = forecast.outlooks(days.today(), items)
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
            "runs_out": outlook[item.pk].runs_out if left > 0 else None,
            "use_by": outlook[item.pk].use_by,
        }
        name = item.section.name if item.section else "Other"
        if not groups or groups[-1]["name"] != name:
            groups.append({"name": name, "rows": []})
        groups[-1]["rows"].append(row)
    moves = [(m, services.describe_move(m)) for m in services.recent_moves(20)]
    return render(
        request,
        "stock/list.html",
        {
            "groups": groups,
            "count": len(items),
            "moves": moves,
            "shops": receipts.SHOPS,
            "recent_receipts": Receipt.objects.all()[:5],
        },
    )


@require_POST
def receipt_new(request):
    """Paste a receipt: known lines are logged now, the rest go to brigit."""
    text = (request.POST.get("text") or "").strip()
    if not receipts.parse(text):
        messages.error(request, "No priced lines found. Paste the receipt's text as it reads.")
        return redirect("stock:list")
    receipt = receipts.take(text, user=request.user, shop=request.POST.get("shop") or "")
    return redirect(receipt)


def receipt_view(request, pk: int):
    receipt = get_object_or_404(Receipt, pk=pk)
    lines = list(receipt.lines.select_related("move__item"))
    total = f"{sum(line.price_pence or 0 for line in lines) / 100:.2f}"
    return render(
        request,
        "stock/receipt.html",
        {"receipt": receipt, "lines": lines, "total": total, "shops": receipts.SHOPS},
    )
