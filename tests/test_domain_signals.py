from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

from quant_framework.domain import (
    MarketStatus,
    PortfolioPosition,
    QuoteSnapshot,
    SignalAction,
    SignalParameters,
    calculate_pb_roe_signal,
    is_quote_stale,
    suggested_board_lot_quantity,
)


NOW = datetime(2026, 7, 13, 6, 0, tzinfo=timezone.utc)
TRADING_DAY = date(2026, 7, 10)


def _quote(**changes) -> QuoteSnapshot:
    values = {
        "symbol": "600000",
        "name": "浦发银行",
        "price": 10.0,
        "previous_close": 9.8,
        "change": 0.2,
        "change_pct": 2.04,
        "open": 9.9,
        "high": 10.1,
        "low": 9.7,
        "volume": 100_000.0,
        "amount": 1_000_000.0,
        "source": "fixture",
        "quote_time": NOW - timedelta(seconds=15),
        "received_at": NOW - timedelta(seconds=10),
        "market_status": MarketStatus.OPEN,
    }
    values.update(changes)
    return QuoteSnapshot(**values)


def _signal(*, current_pb: float, roe: float, has_position: bool = False, **changes):
    values = {
        "quote": _quote(),
        "pb_history": [1.0] * 250 + [2.0] * 250,
        "current_pb": current_pb,
        "roe": roe,
        "data_as_of": TRADING_DAY,
        "latest_completed_trading_day": TRADING_DAY,
        "has_position": has_position,
        "now": NOW,
        "buy_budget": 10_000.0,
        "available_cash": 10_000.0,
    }
    values.update(changes)
    return calculate_pb_roe_signal(**values)


def test_pb_roe_buy_and_sell_boundaries() -> None:
    buy = _signal(current_pb=1.0, roe=10.01)
    at_roe_boundary = _signal(current_pb=1.0, roe=10.0)
    sell = _signal(current_pb=1.5, roe=8.0, has_position=True)
    low_roe_sell = _signal(current_pb=1.0, roe=4.99, has_position=True)

    assert buy.action is SignalAction.BUY
    assert buy.executable_quantity == 1000
    assert at_roe_boundary.action is SignalAction.WATCH
    assert sell.action is SignalAction.SELL
    assert low_roe_sell.action is SignalAction.SELL


def test_stale_quote_or_history_suppresses_signal() -> None:
    stale_quote = _quote(quote_time=NOW - timedelta(seconds=46))
    quote_result = _signal(current_pb=1.0, roe=11.0, quote=stale_quote)
    history_result = _signal(
        current_pb=1.0,
        roe=11.0,
        data_as_of=date(2026, 7, 9),
    )

    assert is_quote_stale(stale_quote, NOW)
    assert quote_result.action is SignalAction.NO_DATA
    assert "STALE_QUOTE" in quote_result.risk_states
    assert history_result.action is SignalAction.NO_DATA
    assert "STALE_HISTORY" in history_result.risk_states


def test_closed_market_is_not_marked_stale_but_blocks_quantity() -> None:
    closed_quote = _quote(
        market_status=MarketStatus.CLOSED,
        quote_time=NOW - timedelta(hours=12),
    )
    result = _signal(current_pb=1.0, roe=11.0, quote=closed_quote)

    assert not is_quote_stale(closed_quote, NOW)
    assert result.action is SignalAction.BUY
    assert result.executable_quantity == 0
    assert "MARKET_CLOSED" in result.risk_states


def test_board_lot_helper_obeys_cash_and_risk_gate() -> None:
    assert suggested_board_lot_quantity(budget=10_000, price=33, available_cash=9_000) == 200
    assert suggested_board_lot_quantity(budget=10_000, price=101, available_cash=10_000) == 0
    assert suggested_board_lot_quantity(budget=10_000, price=10, blocked=True) == 0


def test_signal_calculation_does_not_mutate_position() -> None:
    position = PortfolioPosition(
        symbol="600000",
        name="浦发银行",
        quantity=100,
        cost=9.0,
        buy_date=date(2026, 1, 1),
        current_price=10.0,
    )

    _signal(current_pb=1.0, roe=8.0, has_position=True)

    assert position.quantity == 100
    assert position.unrealized_pnl == 100.0


def test_short_pb_history_returns_no_data() -> None:
    result = _signal(current_pb=1.0, roe=11.0, pb_history=[1.0] * 499)

    assert result.action is SignalAction.NO_DATA
    assert "INSUFFICIENT_PB_HISTORY" in result.risk_states
