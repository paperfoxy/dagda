from django.apps import AppConfig


class StockConfig(AppConfig):
    name = "trackers.stock"
    label = "stock"
    verbose_name = "Stock"

    def ready(self):
        from agent.registry import registry
        from trackers.stock.tracker import StockTracker

        registry.register(StockTracker())

        from trackers.stock import meal_sync

        meal_sync.connect()
