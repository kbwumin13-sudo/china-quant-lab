"""Explicit mapping between shared domain models and the code-based HTTP contract.

The framework domain calls the security identifier ``symbol`` and uses typed
dates/enums. The public dashboard API deliberately exposes the conventional
six-digit A-share field ``code`` and JSON-friendly ISO strings. Keeping that
translation here prevents the persistence and HTTP layers from leaking into
the strategy domain.
"""

from __future__ import annotations

from datetime import date

from quant_framework.domain import (
    MarketStatus,
    QuoteSnapshot as DomainQuoteSnapshot,
    SignalSnapshot as DomainSignalSnapshot,
)

from .models import QuoteSnapshot, SignalSnapshot


def quote_from_domain(value: DomainQuoteSnapshot, *, industry: str | None = None) -> QuoteSnapshot:
    status = {
        MarketStatus.OPEN: "trading",
        MarketStatus.CLOSED: "closed",
        MarketStatus.PRE_OPEN: "pre_open",
        MarketStatus.SUSPENDED: "suspended",
        MarketStatus.UNKNOWN: "unknown",
    }[value.market_status]
    return QuoteSnapshot(
        code=_api_code(value.symbol),
        name=value.name,
        price=value.price,
        previous_close=value.previous_close,
        change=value.change,
        change_pct=value.change_pct,
        open=value.open,
        high=value.high,
        low=value.low,
        volume=value.volume,
        amount=value.amount,
        industry=industry,
        source=value.source,
        quote_time=value.quote_time.isoformat(timespec="seconds"),
        received_at=value.received_at.isoformat(timespec="seconds"),
        market_status=status,
        is_stale=value.stale,
    )


def signal_from_domain(value: DomainSignalSnapshot) -> SignalSnapshot:
    risks = list(value.risk_states)
    return SignalSnapshot(
        code=_api_code(value.symbol),
        action=value.action.value,
        reason=value.reason,
        current_pb=value.current_pb,
        pb_lower=value.pb_lower,
        pb_middle=value.pb_middle,
        pb_upper=value.pb_upper,
        distance_to_lower=value.distance_to_lower,
        distance_to_upper=value.distance_to_upper,
        roe=value.roe,
        history_date=value.data_as_of.isoformat() if isinstance(value.data_as_of, date) else None,
        risk_status=risks[0] if risks else "OK",
        executable_quantity=value.executable_quantity,
    )


def _api_code(symbol: str) -> str:
    digits = "".join(character for character in symbol if character.isdigit())
    return digits[-6:].zfill(6) if digits else symbol
