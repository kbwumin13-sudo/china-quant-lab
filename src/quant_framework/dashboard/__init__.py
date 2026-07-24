"""Local A-share market dashboard."""

from typing import Any

from .adapters import quote_from_domain, signal_from_domain
from .models import PortfolioPosition, QuoteSnapshot, SignalSnapshot
from .provider import AkShareMarketProvider, FallbackMarketProvider, MarketProvider, SinaBaoStockMarketProvider
from .repository import DashboardRepository


def __getattr__(name: str) -> Any:
    """Load application services lazily to avoid dashboard/forecast import cycles."""

    if name == "create_app":
        from .app import create_app

        return create_app
    if name == "DashboardService":
        from .service import DashboardService

        return DashboardService
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

__all__ = [
    "AkShareMarketProvider",
    "DashboardRepository",
    "DashboardService",
    "FallbackMarketProvider",
    "MarketProvider",
    "PortfolioPosition",
    "QuoteSnapshot",
    "SignalSnapshot",
    "SinaBaoStockMarketProvider",
    "create_app",
    "quote_from_domain",
    "signal_from_domain",
]
