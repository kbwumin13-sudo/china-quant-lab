"""Backtrader-based backtest runner."""

from __future__ import annotations

from dataclasses import asdict
from pathlib import Path
from typing import Protocol

import backtrader as bt
import numpy as np
import pandas as pd

from quant_framework.analysis.metrics import calculate_metrics
from quant_framework.backtest.feeds import daily_dataframe_feed
from quant_framework.config import BacktestConfig, BacktestResult
from quant_framework.data import MarketDataRepository, ParquetStore
from quant_framework.execution import configure_backtest_broker
from quant_framework.portfolio import build_allocator
from quant_framework.strategies import STRATEGY_REGISTRY


class EquityRecorder(bt.Analyzer):
    """Record broker value on every bar."""

    def start(self) -> None:
        self.equity = []

    def next(self) -> None:
        self.equity.append(
            {
                "date": self.strategy.datetime.date(0),
                "equity": float(self.strategy.broker.getvalue()),
            }
        )

    def get_analysis(self):  # noqa: ANN201 - backtrader analyzer API.
        return self.equity


class TradeRecorder(bt.Analyzer):
    """Collect completed trades into a lightweight list of dictionaries."""

    def start(self) -> None:
        self.trades = []

    def notify_trade(self, trade) -> None:  # noqa: ANN001 - backtrader trade object.
        if not trade.isclosed:
            return
        entry_value, entry_size = _trade_entry(trade)
        self.trades.append(
            {
                "ref": trade.ref,
                "pnl": float(trade.pnl),
                "pnl_comm": float(trade.pnlcomm),
                "entry_value": entry_value,
                "return_pct": float(trade.pnlcomm / entry_value) if entry_value else 0.0,
                "bar_open": trade.baropen,
                "bar_close": trade.barclose,
                "size": entry_size,
            }
        )

    def get_analysis(self):  # noqa: ANN201 - backtrader analyzer API.
        return self.trades


class DailyDataSource(Protocol):
    """Minimal daily-data contract required by the backtest runner."""

    def load_daily(
        self,
        symbol: str,
        start_date: str | None = None,
        end_date: str | None = None,
    ) -> pd.DataFrame: ...


class BacktestRunner:
    """Run single-symbol daily backtests using a local Parquet data source."""

    def __init__(self, store: DailyDataSource | None = None) -> None:
        self.store = store

    def run(self, config: BacktestConfig) -> BacktestResult:
        store = self.store or _data_source_for(config.data_dir)
        data = store.load_daily(config.symbol, config.start_date, config.end_date)
        data = _prepare_backtest_data(data)
        if data.empty:
            raise ValueError(
                "No tradable data available for the requested backtest range after quality filters."
            )

        strategy_definition = STRATEGY_REGISTRY.resolve(config.strategy.name)
        strategy_params = dict(config.strategy.params)
        if config.portfolio is not None:
            strategy_params["allocator"] = build_allocator(
                config.portfolio.name,
                config.portfolio.params,
            )

        cerebro = bt.Cerebro(stdstats=False)
        configure_backtest_broker(
            cerebro.broker,
            cash=config.cash,
            commission=config.commission,
            slippage=config.slippage,
        )
        cerebro.adddata(daily_dataframe_feed(data), name=config.symbol)
        cerebro.addstrategy(strategy_definition.strategy_class, **strategy_params)
        cerebro.addanalyzer(EquityRecorder, _name="equity_recorder")
        cerebro.addanalyzer(TradeRecorder, _name="trade_recorder")

        runs = cerebro.run(tradehistory=True)
        strategy = runs[0]
        equity_curve = pd.DataFrame(strategy.analyzers.equity_recorder.get_analysis())
        trades = pd.DataFrame(strategy.analyzers.trade_recorder.get_analysis())
        metrics = calculate_metrics(equity_curve)
        metrics["final_value"] = float(equity_curve["equity"].iloc[-1])
        metrics["trade_count"] = float(len(trades))

        return BacktestResult(
            equity_curve=equity_curve,
            trades=trades,
            metrics=metrics,
            params=asdict(config),
            data_range=(
                str(pd.to_datetime(data["date"].iloc[0]).date()),
                str(pd.to_datetime(data["date"].iloc[-1]).date()),
            ),
        )


def _data_source_for(data_dir: str | Path) -> DailyDataSource:
    root = Path(data_dir)
    if root.name in {"market", "valuation_daily"} or (root / "valuation_daily").is_dir():
        return MarketDataRepository(root, refresh_catalog=False)
    return ParquetStore(root)


def _prepare_backtest_data(data: pd.DataFrame) -> pd.DataFrame:
    """Keep unique, tradable bars with finite OHLCV values."""

    required = ["date", "open", "high", "low", "close", "volume"]
    missing = sorted(set(required) - set(data.columns))
    if missing:
        raise ValueError(f"Backtest data is missing required columns: {missing}")

    prepared = data.copy()
    if "trade_status" in prepared.columns:
        prepared = prepared[prepared["trade_status"].astype(str).str.strip().eq("1")]

    prepared["date"] = pd.to_datetime(prepared["date"], errors="coerce")
    for column in required[1:]:
        prepared[column] = pd.to_numeric(prepared[column], errors="coerce")

    finite = np.isfinite(prepared[required[1:]]).all(axis=1)
    positive_prices = prepared[["open", "high", "low", "close"]].gt(0).all(axis=1)
    coherent_prices = (
        prepared["high"].ge(prepared[["open", "close"]].max(axis=1))
        & prepared["low"].le(prepared[["open", "close"]].min(axis=1))
        & prepared["high"].ge(prepared["low"])
    )
    nonnegative_volume = prepared["volume"].ge(0)
    prepared = prepared[
        prepared["date"].notna()
        & finite
        & positive_prices
        & coherent_prices
        & nonnegative_volume
    ]
    return (
        prepared.sort_values("date", kind="stable")
        .drop_duplicates("date", keep="last")
        .reset_index(drop=True)
    )


def _trade_entry(trade) -> tuple[float, float]:  # noqa: ANN001
    """Return opening notional and size from Backtrader trade history."""

    entry_value = 0.0
    entry_size = 0.0
    direction = 0
    for history in trade.history:
        size = float(history.event.size)
        price = abs(float(history.event.price))
        if not size:
            continue
        if not direction:
            direction = 1 if size > 0 else -1
        if size * direction > 0:
            quantity = abs(size)
            entry_size += quantity
            entry_value += quantity * price

    return entry_value, entry_size
