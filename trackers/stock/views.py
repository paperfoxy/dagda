"""The Stock page: a plain list for now (Phase 8.1). Its proper look comes in 8.6."""

from __future__ import annotations

from django.contrib import messages
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from dagda import days
from trackers.stock import forecast, receipts, services
from trackers.stock.models import Move, Receipt, Section, StockItem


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


def shopping_mock(request):
    """MOCK (8.5, for Ben to pick from): the shopping list as ?v=a (LCD checklist),
    b (till roll) or c (two trays), and ?step=finish for the Finish shop step. Real
    needs from the forecast; the "you added" rows, ticks and receipt are made up."""
    from types import SimpleNamespace

    from trackers.stock import shopping

    variant = (
        request.GET.get("v") if request.GET.get("v") in ("a", "b", "c", "d", "e", "f") else "a"
    )
    cover = int(request.GET.get("cover") or shopping.COVER_DAYS)
    rows = shopping.needs(days.today(), cover)
    extra = [
        ("birthday card", "Household", "1", "you added"),
        ("coffee beans", "Cupboard", "1 bag", "you added"),
        ("semi-skimmed milk", "Dairy and eggs", "2 pints", "below 2 pints"),
        ("egg", "Dairy and eggs", "6", "runs out Fri"),
        ("wholemeal bread", "Bakery", "1 loaf", "runs out Fri"),
        ("tinned tomatoes", "Cupboard", "2 tins", "below 2"),
        ("onion", "Fruit and veg", "3", "runs out Sat"),
        ("bin bag", "Household", "1 roll", "out"),
    ]
    for name, section, buy, reason in extra:
        rows.append(
            SimpleNamespace(
                item=SimpleNamespace(name=name, pk=0),
                buy_text=buy,
                have_text="",
                reason=reason,
                urgent=reason == "out",
                section=section,
                manual=True,
            )
        )
    order = {name: n for n, name in enumerate(s.name for s in Section.objects.all())}
    rows.sort(key=lambda r: (order.get(r.section, 99), not r.urgent))
    for n, row in enumerate(rows):
        row.ticked = n in (0, 3, 5, 9)
    groups: list[dict] = []
    for row in rows:
        if not groups or groups[-1]["name"] != row.section:
            groups.append({"name": row.section, "rows": []})
        groups[-1]["rows"].append(row)
    for group in groups:
        group["open"] = any(not r.ticked for r in group["rows"])
    basket = [r for r in rows if r.ticked]
    suggest = [
        ("egg", "6", "you use about 10 a week"),
        ("wholemeal bread", "1", "you use about 1 a week"),
    ]
    receipt_check = [
        ("SEMI SKIMMED MILK 2.272L", "1.65", "semi-skimmed milk", "ticked + receipt"),
        ("WHOLEMEAL LOAF 800G", "1.15", "wholemeal bread", "ticked + receipt"),
        ("TOILET TISSUE 9PK", "4.50", "toilet roll", "on the receipt only"),
        ("DARK CHOC 100G", "1.10", "dark chocolate", "on the receipt only"),
        ("", "", "banana", "ticked, not on the receipt"),
        ("", "", "birthday card", "ticked, not on the receipt"),
    ]
    return render(
        request,
        "stock/shopping_mock.html",
        {
            "v": variant,
            "variants": [
                ("a", "LCD checklist"),
                ("b", "Till roll"),
                ("c", "Two trays"),
                ("d", "Flap board"),
                ("e", "Label strips"),
                ("f", "Card file"),
            ],
            "step": request.GET.get("step", ""),
            "groups": groups,
            "count": len(rows),
            "basket": basket,
            "cover": cover,
            "suggest": suggest,
            "receipt_check": receipt_check,
        },
    )
