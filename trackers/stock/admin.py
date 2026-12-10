from django.contrib import admin

from trackers.stock.models import Move, Product, Section, StockItem

admin.site.register(Section)
admin.site.register(StockItem)
admin.site.register(Product)
admin.site.register(Move)
