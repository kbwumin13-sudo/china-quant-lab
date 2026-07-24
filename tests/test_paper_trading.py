from __future__ import annotations

from dataclasses import replace
import sqlite3

from quant_framework.dashboard.models import QuoteSnapshot, SignalSnapshot
from quant_framework.dashboard.paper_trading import PaperTradingEngine
from quant_framework.dashboard.repository import DashboardRepository


def quote(*, price: float = 10.0, quote_time: str = "2026-07-14T10:00:00+08:00", stale: bool = False) -> QuoteSnapshot:
    return QuoteSnapshot(
        code="000001",
        name="平安银行",
        price=price,
        previous_close=9.9,
        change=price - 9.9,
        change_pct=(price / 9.9 - 1) * 100,
        source="fake",
        quote_time=quote_time,
        received_at=quote_time,
        market_status="trading",
        is_stale=stale,
    )


def signal(action: str, *, risk_status: str = "OK") -> SignalSnapshot:
    return SignalSnapshot(
        code="000001",
        action=action,
        reason=f"paper {action.lower()}",
        risk_status=risk_status,
    )


def test_paper_engine_buys_once_in_board_lots_with_costs(tmp_path) -> None:
    repository = DashboardRepository(tmp_path / "dashboard.sqlite3")
    engine = PaperTradingEngine(repository)

    assert engine.process([quote()], [signal("BUY")]) == 1
    assert engine.process([quote()], [signal("BUY")]) == 0

    position = repository.list_paper_positions()[0]
    order = repository.list_paper_orders()[0]
    account = repository.get_paper_account()
    assert position["quantity"] == 9900
    assert position["quantity"] % 100 == 0
    assert order["fill_price"] > order["requested_price"]
    assert order["commission"] > 0
    assert account["cash"] < account["initial_cash"]
    assert len(repository.list_paper_orders()) == 1


def test_paper_engine_sells_full_position_and_records_realized_pnl(tmp_path) -> None:
    repository = DashboardRepository(tmp_path / "dashboard.sqlite3")
    engine = PaperTradingEngine(repository)
    engine.process([quote(price=10.0)], [signal("BUY")])

    fills = engine.process(
        [quote(price=11.0, quote_time="2026-07-14T10:01:00+08:00")],
        [signal("SELL")],
    )

    assert fills == 1
    assert repository.list_paper_positions() == []
    sell = repository.list_paper_orders()[0]
    assert sell["side"] == "SELL"
    assert sell["realized_pnl"] > 0
    assert repository.get_paper_account()["cash"] > 1_000_000


def test_paper_engine_respects_pause_stale_quotes_and_risk_gate(tmp_path) -> None:
    repository = DashboardRepository(tmp_path / "dashboard.sqlite3")
    engine = PaperTradingEngine(repository)

    assert engine.process([quote(stale=True)], [signal("BUY")]) == 0
    assert engine.process([quote()], [signal("BUY", risk_status="LIMIT_MOVE")]) == 0
    repository.configure_paper_account(enabled=False)
    assert engine.process([quote()], [signal("BUY")]) == 0
    assert repository.list_paper_orders() == []


def test_paper_engine_caps_total_exposure_and_position_count(tmp_path) -> None:
    repository = DashboardRepository(tmp_path / "dashboard.sqlite3")
    engine = PaperTradingEngine(repository)
    quotes = [
        replace(quote(), code=f"00000{index}", name=f"股票{index}")
        for index in range(1, 7)
    ]
    signals = [
        replace(signal("BUY"), code=market_quote.code)
        for market_quote in quotes
    ]

    fills = engine.process(quotes, signals)

    account = repository.get_paper_account()
    assert fills == 5
    assert len(repository.list_paper_positions()) == account["max_positions"] == 5
    assert account["cash"] >= account["initial_cash"] * (1 - account["max_gross_fraction"])


def test_repository_migrates_existing_paper_account_risk_columns(tmp_path) -> None:
    database = tmp_path / "dashboard.sqlite3"
    with sqlite3.connect(database) as connection:
        connection.execute(
            """CREATE TABLE paper_account(
                   id INTEGER PRIMARY KEY, initial_cash REAL NOT NULL, cash REAL NOT NULL,
                   enabled INTEGER NOT NULL, commission REAL NOT NULL, slippage REAL NOT NULL,
                   max_position_fraction REAL NOT NULL, updated_at TEXT NOT NULL
               )"""
        )
        connection.execute(
            "INSERT INTO paper_account VALUES(1,1000000,1000000,1,0.0003,0.0001,0.1,'now')"
        )

    account = DashboardRepository(database).get_paper_account()

    assert account["max_gross_fraction"] == 0.5
    assert account["max_positions"] == 5
