"""The Stock page: a plain list for now (Phase 8.1). Its proper look comes in 8.6."""

from __future__ import annotations

from django.contrib import messages
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_POST

from dagda import days
from trackers.stock import receipts, services, shopping, trips
from trackers.stock.models import ListAdd, Receipt, ShoppingPrefs, StockItem, Trip


def stock_list(request):
    """The Stock page as an LCD ledger (Ben picked B, 10 Dec): each item by shop section
    with a level bar against its keep line, what's left, when it runs out, and the last
    price with its trend. The side third has the shopping list, use soon, what was spent,
    the receipt box and the latest changes."""
    from trackers.stock import page

    today = days.today()
    found = page.rows(today)
    return render(
        request,
        "stock/list.html",
        {
            "groups": page.groups(found),
            "count": len(found),
            "s": page.summary(today, found),
            "moves": [(m, services.describe_move(m)) for m in services.recent_moves(12)],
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


def _shopping_context(request) -> dict:
    prefs = ShoppingPrefs.get()
    trip = Trip.current()
    today = days.today()
    found = shopping.rows(today, prefs.cover_days, trip)
    return {
        "groups": shopping.groups(found),
        "count": len(found),
        "basket": [r for r in found if r.tick],
        "cover": prefs.cover_days,
        "levels": request.GET.get("levels") == "1",
        "suggest": shopping.suggestions(today),
    }


def shopping_list(request):
    """The shopping list as a card file (Ben picked F, 9 Dec): one drawer per shop
    section. Tapping a card ticks it into the basket; nothing is logged until Finish
    shop."""
    return render(request, "stock/shopping.html", _shopping_context(request))


def _back(request, levels: bool = False):
    url = reverse("stock:shopping")
    return redirect(url + ("?levels=1" if levels or request.POST.get("levels") else ""))


@require_POST
def shopping_tick(request, key: str):
    row = shopping.find_row(key, days.today())
    if row is not None:
        shopping.toggle(row)
    if request.headers.get("HX-Request") and row is not None:
        context = _shopping_context(request)
        context.update(row=row, levels=bool(request.POST.get("levels")), oob_basket=True)
        return render(request, "stock/_shop_card.html", context)
    return _back(request)


@require_POST
def shopping_cover(request):
    prefs = ShoppingPrefs.get()
    step = 1 if request.POST.get("dir") == "up" else -1
    prefs.cover_days = min(14, max(1, prefs.cover_days + step))
    prefs.save(update_fields=["cover_days"])
    return _back(request)


@require_POST
def shopping_add(request):
    text = (request.POST.get("text") or "").strip()
    if text:
        shopping.add(text)
    return _back(request)


@require_POST
def shopping_remove(request, pk: int):
    shopping.remove(get_object_or_404(ListAdd, pk=pk, done_at__isnull=True))
    return _back(request)


@require_POST
def shopping_level(request, pk: int):
    item = get_object_or_404(StockItem, pk=pk)
    if request.POST.get("set"):
        try:
            item.keep_at_least = float(request.POST["set"]) or None
        except ValueError:
            return _back(request)
        item.save(update_fields=["keep_at_least"])
        messages.success(
            request,
            f"Keeping at least {services.fmt_short(item, item.keep_at_least or 0)} {item.name}.",
        )
        return _back(request)
    shopping.step_level(item, 1 if request.POST.get("dir") == "up" else -1)
    return _back(request, levels=True)


def shopping_finish(request):
    """Finish shop: the basket, the receipt (optional), then what gets logged."""
    trip = Trip.current()
    if trip is None or not trip.ticks.exists():
        if request.method == "POST" and not (request.POST.get("text") or "").strip():
            messages.info(request, "The basket is empty: tick what you got first.")
            return redirect("stock:shopping")
        trip = trip or Trip.objects.create()
    text = (request.POST.get("text") or "").strip()
    action = request.POST.get("action", "")
    if request.method == "POST" and action == "save":
        trip = trips.finish(trip, text, form=request.POST, user=request.user)
        got = trip.ticks.count()
        messages.success(
            request,
            f"Shop saved: {got} ticked thing{'s' if got != 1 else ''}"
            + (" and the receipt." if text else "."),
        )
        if trip.receipt_id:
            return redirect(trip.receipt.get_absolute_url())
        return redirect("entry_detail", trip.entry_id)
    ticks = list(trip.ticks.select_related("item"))
    return render(
        request,
        "stock/finish.html",
        {
            "trip": trip,
            "ticks": ticks,
            "text": text,
            "read": request.method == "POST" and action == "read",
            "plan": trips.plan(trip, text),
            "stocked": [t for t in ticks if t.item_id],
        },
    )
