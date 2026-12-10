"""Stock (Phase 8): food and household things kept at home, as a ledger.

Every purchase, use, throw-away and stock check is a Move; what you have now is worked
out from the moves (services.levels), never stored. Each move carries the entry and
task that made it, so undo removes only what that entry did.

A StockItem is generic ("semi-skimmed milk", "washing-up liquid"): the shopping list
says "milk", not a brand. Brands and packs are Products under it, which carry barcodes,
receipt names and prices (Ben, 9 Dec). A food item links to its meals Food.
"""

from __future__ import annotations

import re

from django.conf import settings
from django.db import models
from django.urls import reverse


def normalise(name: str) -> str:
    return " ".join(name.lower().split())


def singular(key: str) -> str:
    """ "tins of tomatoes" -> "tin of tomatoes", "eggs" -> "egg", "batteries" -> "battery"."""
    words = key.split(" ")
    i = words.index("of") - 1 if "of" in words[1:] else len(words) - 1
    w = words[i]
    if len(w) > 3 and w.endswith("ies"):
        w = w[:-3] + "y"
    elif len(w) > 3 and re.search(r"(ches|shes|xes|sses|oes)$", w):
        w = w[:-2]
    elif len(w) > 2 and w.endswith("s") and not w.endswith("ss"):
        w = w[:-1]
    words[i] = w
    return " ".join(words)


class Section(models.Model):
    """A part of the shop, for sorting the shopping list ("Dairy and eggs")."""

    name = models.CharField(max_length=40, unique=True)
    order = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ["order", "name"]

    def __str__(self) -> str:
        return self.name


class StockItem(models.Model):
    class Kind(models.TextChoices):
        FOOD = "food", "Food"
        HOUSEHOLD = "household", "Household"

    class Unit(models.TextChoices):
        GRAMS = "g", "g"
        ML = "ml", "ml"
        COUNT = "count", "count"

    name = models.CharField(max_length=80)
    key = models.CharField(max_length=80, unique=True, editable=False)
    kind = models.CharField(max_length=10, choices=Kind.choices, default=Kind.FOOD)
    unit = models.CharField(
        max_length=5,
        choices=Unit.choices,
        default=Unit.COUNT,
        help_text="What amounts are kept in: grams, ml, or a count of things.",
    )
    pack_size = models.FloatField(
        null=True, blank=True, help_text="How much one usual pack holds, in the unit."
    )
    pack_label = models.CharField(
        max_length=40, blank=True, help_text='What one pack is called: "bottle", "bag", "tin".'
    )
    section = models.ForeignKey(
        Section, null=True, blank=True, related_name="items", on_delete=models.SET_NULL
    )
    keep_at_least = models.FloatField(
        null=True, blank=True, help_text="Put on the shopping list below this, in the unit."
    )
    shelf_days = models.PositiveIntegerField(
        null=True, blank=True, help_text="Roughly how many days it keeps once bought."
    )
    food = models.ForeignKey(
        "meals.Food",
        null=True,
        blank=True,
        related_name="stock_items",
        on_delete=models.SET_NULL,
        help_text="The meals food this is, for food items.",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["name"]

    def __str__(self) -> str:
        return self.name

    def save(self, *args, **kwargs):
        self.name = " ".join(self.name.split())
        self.key = normalise(self.name)
        super().save(*args, **kwargs)

    def get_absolute_url(self) -> str:
        return reverse("stock:list") + f"#item-{self.pk}"


class Product(models.Model):
    """A brand or pack of a stock item ("Cravendale 2 l"). Several can share one item."""

    item = models.ForeignKey(StockItem, related_name="products", on_delete=models.CASCADE)
    brand = models.CharField(max_length=60, blank=True)
    name = models.CharField(max_length=120, blank=True, help_text="As the pack says it.")
    barcode = models.CharField(max_length=20, blank=True, db_index=True)
    pack_size = models.FloatField(null=True, blank=True, help_text="In the item's unit.")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["item__name", "brand", "name"]

    def __str__(self) -> str:
        return " ".join(p for p in (self.brand, self.name or self.item.name) if p)


class Batch(models.Model):
    """A batch cooked to eat over several meals ("made a pot of chilli, 4 portions",
    Ben, 9 Dec): its ingredients came out of stock and its portions went in, as the
    item for its recipe. Eating the dish later takes portions, not the ingredients."""

    recipe = models.ForeignKey("meals.Food", related_name="batches", on_delete=models.CASCADE)
    portions = models.FloatField()
    at = models.DateTimeField()
    source_entry = models.ForeignKey(
        "journal.Entry",
        null=True,
        blank=True,
        related_name="stock_batches",
        on_delete=models.SET_NULL,
    )
    source_job = models.ForeignKey(
        "journal.Job",
        null=True,
        blank=True,
        related_name="stock_batches",
        on_delete=models.SET_NULL,
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-at", "-id"]
        verbose_name_plural = "batches"

    def __str__(self) -> str:
        return f"{self.recipe} x{self.portions:g}"


class Move(models.Model):
    """One change to what's in stock. A check sets the amount outright; the others add
    (bought) or take away (used, thrown) `amount`, in the item's unit."""

    class Kind(models.TextChoices):
        BOUGHT = "bought", "Bought"
        MADE = "made", "Made"
        USED = "used", "Used"
        THROWN = "thrown", "Thrown away"
        CHECKED = "checked", "Checked"

    item = models.ForeignKey(StockItem, related_name="moves", on_delete=models.CASCADE)
    product = models.ForeignKey(
        Product, null=True, blank=True, related_name="moves", on_delete=models.SET_NULL
    )
    kind = models.CharField(max_length=8, choices=Kind.choices)
    amount = models.FloatField()
    meal = models.ForeignKey(
        "meals.Meal",
        null=True,
        blank=True,
        related_name="stock_moves",
        on_delete=models.CASCADE,
        help_text="The meal that ate it; kept in step with the meal (stock.meal_sync).",
    )
    batch = models.ForeignKey(
        Batch,
        null=True,
        blank=True,
        related_name="moves",
        on_delete=models.CASCADE,
        help_text="The batch cooking that used or made it.",
    )
    price_pence = models.PositiveIntegerField(
        null=True, blank=True, help_text="What a purchase cost in all, when known."
    )
    use_by = models.DateField(
        null=True, blank=True, help_text="A purchase's use-by date, when typed."
    )
    at = models.DateTimeField()
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL
    )
    source_entry = models.ForeignKey(
        "journal.Entry",
        null=True,
        blank=True,
        related_name="stock_moves",
        on_delete=models.SET_NULL,
        help_text="The entry that added it; undoing that entry removes it.",
    )
    source_job = models.ForeignKey(
        "journal.Job",
        null=True,
        blank=True,
        related_name="stock_moves",
        on_delete=models.SET_NULL,
        help_text="The task that added it; stopping that task removes it.",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-at", "-id"]
        indexes = [models.Index(fields=["item", "at"])]

    def __str__(self) -> str:
        return f"{self.kind} {self.amount:g} {self.item.unit} {self.item.name}"

    @property
    def sign(self) -> int:
        return 1 if self.kind in ADDS else -1


ADDS = (Move.Kind.BOUGHT, Move.Kind.MADE)


class Receipt(models.Model):
    """A pasted receipt (Phase 8.3). Its lines Dagda already knows are logged in
    Python; the rest go to brigit as one task. The entry holds its moves for undo."""

    shop = models.CharField(max_length=60, blank=True)
    at = models.DateTimeField()
    text = models.TextField()
    entry = models.ForeignKey(
        "journal.Entry", null=True, blank=True, related_name="receipts", on_delete=models.SET_NULL
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-at", "-id"]

    def __str__(self) -> str:
        return f"{self.shop or 'Receipt'} {self.at:%Y-%m-%d}"

    def get_absolute_url(self) -> str:
        return reverse("stock:receipt", args=[self.pk])


class ReceiptLine(models.Model):
    class Status(models.TextChoices):
        MATCHED = "matched", "Known"  # logged in Python from a saved receipt name
        WAITING = "waiting", "With brigit"
        LOGGED = "logged", "Logged by brigit"
        SKIPPED = "skipped", "Not stock"  # a bag charge, a deposit

    receipt = models.ForeignKey(Receipt, related_name="lines", on_delete=models.CASCADE)
    text = models.CharField(max_length=120, help_text="The name as printed.")
    key = models.CharField(max_length=120)
    quantity = models.FloatField(default=1)
    weight_g = models.FloatField(null=True, blank=True, help_text="For a weighed line.")
    price_pence = models.IntegerField(null=True, blank=True, help_text="After any discount.")
    status = models.CharField(max_length=8, choices=Status.choices, default=Status.WAITING)
    move = models.ForeignKey(
        Move, null=True, blank=True, related_name="receipt_lines", on_delete=models.SET_NULL
    )

    class Meta:
        ordering = ["id"]

    def __str__(self) -> str:
        return self.text

    @property
    def price_text(self) -> str:
        return "–" if self.price_pence is None else f"{self.price_pence / 100:.2f}"

    @property
    def amount_text(self) -> str:
        if self.weight_g:
            return f"{self.weight_g / 1000:g} kg"
        return f"×{self.quantity:g}" if self.quantity != 1 else ""

    def label(self) -> str:
        parts = [self.text]
        if self.weight_g:
            parts.append(f"{self.weight_g / 1000:g} kg")
        elif self.quantity != 1:
            parts.append(f"x{self.quantity:g}")
        if self.price_pence is not None:
            parts.append(f"£{self.price_pence / 100:.2f}")
        return ", ".join(parts)


class ReceiptName(models.Model):
    """What a receipt line means, learned the first time brigit logs it, so the same
    line is logged in Python next time. `shop` blank = any shop."""

    shop = models.CharField(max_length=60, blank=True)
    key = models.CharField(max_length=120)
    item = models.ForeignKey(
        StockItem, null=True, blank=True, related_name="receipt_names", on_delete=models.CASCADE
    )
    product = models.ForeignKey(
        Product, null=True, blank=True, related_name="receipt_names", on_delete=models.SET_NULL
    )
    amount = models.FloatField(
        null=True, blank=True, help_text="In the item's unit, for one of the line's quantity."
    )
    skip = models.BooleanField(default=False, help_text="Not stock (a bag charge).")

    class Meta:
        constraints = [models.UniqueConstraint(fields=["shop", "key"], name="one_receipt_name")]

    def __str__(self) -> str:
        return f"{self.key} -> {'skip' if self.skip else self.item}"


class ShoppingPrefs(models.Model):
    """The shopping list's settings, changed on the list itself (one row)."""

    cover_days = models.PositiveSmallIntegerField(
        default=3, help_text="List things that run out within this many days."
    )

    def __str__(self) -> str:
        return f"Cover {self.cover_days} days"

    @classmethod
    def get(cls) -> ShoppingPrefs:
        return cls.objects.get_or_create(pk=1)[0]


class ListAdd(models.Model):
    """Something put on the shopping list by hand or by brigit, as well as what the
    forecast lists. A stock item when one is known; else just a name (a birthday card).
    It comes off when a Finish shop takes it, or when removed."""

    item = models.ForeignKey(
        StockItem, null=True, blank=True, related_name="list_adds", on_delete=models.CASCADE
    )
    name = models.CharField(max_length=80)
    amount = models.FloatField(null=True, blank=True, help_text="In the item's unit.")
    added_at = models.DateTimeField(auto_now_add=True)
    done_at = models.DateTimeField(null=True, blank=True)
    source_entry = models.ForeignKey(
        "journal.Entry",
        null=True,
        blank=True,
        related_name="list_adds",
        on_delete=models.SET_NULL,
    )
    source_job = models.ForeignKey(
        "journal.Job", null=True, blank=True, related_name="list_adds", on_delete=models.SET_NULL
    )

    class Meta:
        ordering = ["added_at", "id"]

    def __str__(self) -> str:
        return self.name


class Trip(models.Model):
    """A shop: ticks fill the basket and log nothing; Finish shop logs the basket and
    the receipt together, so nothing counts twice (Ben, 9 Dec)."""

    started_at = models.DateTimeField(auto_now_add=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    receipt = models.ForeignKey(
        Receipt, null=True, blank=True, related_name="trips", on_delete=models.SET_NULL
    )
    entry = models.ForeignKey(
        "journal.Entry", null=True, blank=True, related_name="trips", on_delete=models.SET_NULL
    )

    class Meta:
        ordering = ["-started_at", "-id"]

    def __str__(self) -> str:
        return f"Shop {self.started_at:%Y-%m-%d}"

    @classmethod
    def current(cls) -> Trip | None:
        return cls.objects.filter(finished_at__isnull=True).first()


class Tick(models.Model):
    """One thing in the basket on a trip: a stock item, or a by-hand add with no item."""

    trip = models.ForeignKey(Trip, related_name="ticks", on_delete=models.CASCADE)
    item = models.ForeignKey(
        StockItem, null=True, blank=True, related_name="ticks", on_delete=models.CASCADE
    )
    add = models.ForeignKey(
        ListAdd, null=True, blank=True, related_name="ticks", on_delete=models.CASCADE
    )
    name = models.CharField(max_length=80)
    amount = models.FloatField(null=True, blank=True, help_text="In the item's unit.")
    move = models.ForeignKey(
        Move, null=True, blank=True, related_name="ticks", on_delete=models.SET_NULL
    )
    at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["at", "id"]

    def __str__(self) -> str:
        return self.name

    @property
    def amount_text(self) -> str:
        from trackers.stock.services import fmt_short

        if self.item is None or self.amount is None:
            return ""
        return fmt_short(self.item, self.amount)
