"""Pasted receipts (Phase 8.3): Python reads the lines, known names skip brigit."""

from datetime import datetime

import pytest
from django.urls import reverse
from django.utils import timezone

from agent.contract import ToolContext
from journal import queue
from journal.models import Entry, Job
from trackers.stock import receipts, services
from trackers.stock.models import Move, Receipt, ReceiptLine, ReceiptName
from trackers.stock.tracker import StockTracker

pytestmark = pytest.mark.django_db

TESCO = """TESCO Stores Ltd
Leeds Extra
TESCO SEMI SKIMMED MILK 2.272L     £1.65
2 x HEINZ BAKED BEANS 415G         £2.20
Clubcard Price                     -£0.40
BANANAS LOOSE
0.840 kg @ £0.90/kg                £0.76
CARRIER BAG                        £0.10
SUBTOTAL                           £4.31
TOTAL                              £4.31
VISA                               £4.31
CHANGE DUE                         £0.00
"""


def test_parse_reads_names_quantities_weights_and_discounts():
    lines = receipts.parse(TESCO)
    assert [(line.text, line.quantity, line.weight_g, line.price_pence) for line in lines] == [
        ("TESCO SEMI SKIMMED MILK 2.272L", 1, None, 165),
        ("HEINZ BAKED BEANS 415G", 2, None, 180),
        ("BANANAS LOOSE", 1, 840, 76),
        ("CARRIER BAG", 1, None, 10),
    ]
    assert receipts.shop_in(TESCO) == "Tesco"


def test_price_on_the_line_after_and_trailing_minus():
    text = "ALDI\nFRESH MILK\n1.45 A\nEGGS 12PK 2.19\nPRICE CUT 0.20-\n"
    lines = receipts.parse(text)
    assert [(line.text, line.price_pence) for line in lines] == [
        ("FRESH MILK", 145),
        ("EGGS 12PK", 199),
    ]


def test_log_box_paste_is_read_as_a_receipt():
    assert receipts.looks_like_receipt(TESCO)
    assert not receipts.looks_like_receipt("had lunch, £5.50 meal deal")
    entry = queue.enqueue_entry(TESCO)
    assert entry.source == Entry.Source.RECEIPT
    receipt = Receipt.objects.get(entry=entry)
    assert receipt.shop == "Tesco" and receipt.lines.count() == 4
    job = entry.jobs.get()
    assert job.kind == Job.Kind.TASK and job.tracker == "stock"
    assert "[line" in job.instruction and "CARRIER BAG" in job.instruction


def _ctx(entry):
    return ToolContext(now=timezone.make_aware(datetime(2026, 12, 9, 18)), entry=entry)


def _run(tool_name, ctx, **arguments):
    tool = next(t for t in StockTracker().tools() if t.name == tool_name)
    return tool.handler(ctx, tool.args.model_validate(arguments))


def _brigit_logs(receipt):
    """What brigit would do with the Tesco receipt's new lines."""
    ctx = _ctx(receipt.entry)
    by_text = {line.text: line.pk for line in receipt.lines.all()}
    r = _run(
        "log_purchase",
        ctx,
        items=[
            {
                "name": "semi-skimmed milk",
                "brand": "Tesco",
                "kept_in": "ml",
                "section": "Dairy and eggs",
                "pack_size": 2.272,
                "pack_unit": "l",
                "pack_label": "bottle",
                "receipt_line": by_text["TESCO SEMI SKIMMED MILK 2.272L"],
            },
            {
                "name": "baked beans",
                "brand": "Heinz",
                "kept_in": "count",
                "pack_label": "tin",
                "section": "Cupboard",
                "receipt_line": by_text["HEINZ BAKED BEANS 415G"],
            },
            {
                "name": "banana",
                "kept_in": "g",
                "section": "Fruit and veg",
                "receipt_line": by_text["BANANAS LOOSE"],
            },
        ],
    )
    assert r.ok, r.message
    assert _run("skip_receipt_lines", ctx, lines=[by_text["CARRIER BAG"]]).ok


def test_brigit_logs_new_lines_and_dagda_learns_them():
    first = receipts.take(TESCO)
    _brigit_logs(first)
    assert services.level(services.find("baked beans")) == 2
    assert services.level(services.find("banana")) == 840
    milk = services.find("semi-skimmed milk")
    assert milk.pack_size == 2272 and services.level(milk) == 2272
    beans_move = Move.objects.get(item__key="baked beans")
    assert beans_move.price_pence == 180 and beans_move.product.brand == "Heinz"
    statuses = set(first.lines.values_list("status", flat=True))
    assert statuses == {"logged", "skipped"}
    assert ReceiptName.objects.count() == 4

    # The same receipt again: every line is known, so no brigit task at all.
    second = receipts.take(TESCO.replace("0.840 kg", "1.200 kg"))
    assert not second.entry.jobs.exists()
    assert set(second.lines.values_list("status", flat=True)) == {"matched", "skipped"}
    assert services.level(services.find("baked beans")) == 4
    assert services.level(services.find("banana")) == 840 + 1200
    assert services.level(milk) == 2 * 2272
    # Undoing the second receipt's entry takes only its moves back.
    StockTracker().undo_entry(second.entry)
    assert services.level(services.find("baked beans")) == 2


def test_a_line_from_another_receipt_is_refused():
    first = receipts.take(TESCO)
    other = receipts.take("ASDA\nMILK 1.00\nBREAD 1.00\nEGGS 2.00\n")
    line = first.lines.first()
    r = _run(
        "log_purchase",
        _ctx(other.entry),
        items=[
            {"name": "milk", "kept_in": "ml", "section": "Dairy and eggs", "receipt_line": line.pk}
        ],
    )
    assert not r.ok and "not on this receipt" in r.message


def test_price_trend():
    receipts.take(TESCO)
    _brigit_logs(Receipt.objects.get())
    beans = services.find("baked beans")
    [(_, each)] = services.price_history(beans)
    assert each == 0.9
    assert "last paid £0.90 per tin" in services.describe_item(beans)


def test_receipt_pages(client, django_user_model):
    client.force_login(django_user_model.objects.create_user("ben", password="pw"))
    page = client.post(reverse("stock:receipt_new"), {"text": TESCO, "shop": ""})
    receipt = Receipt.objects.get()
    assert page.status_code == 302 and page.url == receipt.get_absolute_url()
    shown = client.get(page.url).content.decode()
    assert "BANANAS LOOSE" in shown and "0.84 kg" in shown and "<th>4.31</th>" in shown
    assert "Paste a receipt" in client.get(reverse("stock:list")).content.decode()
    nothing = client.post(reverse("stock:receipt_new"), {"text": "hello"})
    assert nothing.status_code == 302 and Receipt.objects.count() == 1
    assert ReceiptLine.objects.count() == 4
