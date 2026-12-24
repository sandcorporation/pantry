from django.apps import AppConfig


class StockConfig(AppConfig):
    name = "stock"

    def ready(self) -> None:
        from stock import tools  # noqa: F401 — MCP 도구 등록
