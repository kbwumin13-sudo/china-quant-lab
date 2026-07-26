"""Shared domain models used by data, strategy, API, and UI layers."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from enum import StrEnum
from typing import Any


class MarketStatus(StrEnum):
    """Trading state reported by a quote provider."""

    OPEN = "OPEN"
    CLOSED = "CLOSED"
    PRE_OPEN = "PRE_OPEN"
    SUSPENDED = "SUSPENDED"
    UNKNOWN = "UNKNOWN"


class SignalAction(StrEnum):
    """Research signal; never an instruction to execute a trade."""

    BUY = "BUY"
    SELL = "SELL"
    HOLD = "HOLD"
    WATCH = "WATCH"
    NO_DATA = "NO_DATA"


@dataclass(frozen=True)
class QuoteSnapshot:
    symbol: str
    name: str
    price: float | None
    previous_close: float | None
    change: float | None
    change_pct: float | None
    open: float | None
    high: float | None
    low: float | None
    volume: float | None
    amount: float | None
    source: str
    quote_time: datetime
    received_at: datetime
    market_status: MarketStatus = MarketStatus.UNKNOWN
    stale: bool = False
    suspended: bool = False
    at_limit_up: bool = False
    at_limit_down: bool = False


@dataclass(frozen=True)
class SignalSnapshot:
    symbol: str
    action: SignalAction
    reason: str
    current_pb: float | None
    pb_middle: float | None
    pb_lower: float | None
    pb_upper: float | None
    distance_to_lower: float | None
    distance_to_upper: float | None
    roe: float | None
    parameters: dict[str, Any]
    data_as_of: date | None
    risk_states: tuple[str, ...] = ()
    executable_quantity: int = 0


@dataclass(frozen=True)
class PortfolioPosition:
    symbol: str
    name: str
    quantity: int
    cost: float
    buy_date: date
    current_price: float | None = None
    market_value: float | None = field(init=False)
    unrealized_pnl: float | None = field(init=False)
    unrealized_pnl_pct: float | None = field(init=False)

    def __post_init__(self) -> None:
        if self.quantity <= 0:
            raise ValueError("Position quantity must be positive.")
        if self.cost <= 0:
            raise ValueError("Position cost must be positive.")
        if self.current_price is None:
            market_value = unrealized_pnl = unrealized_pnl_pct = None
        else:
            market_value = self.quantity * self.current_price
            cost_value = self.quantity * self.cost
            unrealized_pnl = market_value - cost_value
            unrealized_pnl_pct = unrealized_pnl / cost_value
        object.__setattr__(self, "market_value", market_value)
        object.__setattr__(self, "unrealized_pnl", unrealized_pnl)
        object.__setattr__(self, "unrealized_pnl_pct", unrealized_pnl_pct)
