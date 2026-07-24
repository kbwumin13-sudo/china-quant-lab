"""Domain models used by the dashboard service boundary."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime
from typing import Literal


SignalAction = Literal["BUY", "SELL", "HOLD", "WATCH", "NO_DATA"]


@dataclass(frozen=True)
class QuoteSnapshot:
    code: str
    name: str
    price: float | None
    previous_close: float | None
    change: float | None
    change_pct: float | None
    open: float | None = None
    high: float | None = None
    low: float | None = None
    volume: float | None = None
    amount: float | None = None
    industry: str | None = None
    source: str = "unknown"
    quote_time: str | None = None
    received_at: str | None = None
    market_status: str = "unknown"
    is_stale: bool = False

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass(frozen=True)
class SignalSnapshot:
    code: str
    action: SignalAction
    reason: str
    current_pb: float | None = None
    pb_lower: float | None = None
    pb_middle: float | None = None
    pb_upper: float | None = None
    distance_to_lower: float | None = None
    distance_to_upper: float | None = None
    roe: float | None = None
    history_date: str | None = None
    calculated_at: str | None = None
    risk_status: str = "OK"
    executable_quantity: int | None = None

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass(frozen=True)
class PortfolioPosition:
    id: int
    code: str
    name: str
    quantity: int
    cost: float
    buy_date: str
    current_price: float | None = None
    market_value: float | None = None
    pnl: float | None = None
    pnl_pct: float | None = None

    def to_dict(self) -> dict:
        return asdict(self)


def utc_now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")
