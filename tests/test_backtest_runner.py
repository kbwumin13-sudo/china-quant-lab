from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from quant_framework.backtest import BacktestRunner
from quant_framework.backtest.runner import _prepare_backtest_data
from quant_framework.config import BacktestConfig, StrategyConfig
from quant_framework.data.acquisition import MarketParquetStore
from quant_framework.data.store import ParquetStore


def test_backtest_runner_returns_metrics_and_equity_curve(tmp_path) -> None:
    dates = pd.date_range("2024-01-01", periods=100, freq="D")
    closes = list(range(10, 110))
    df = pd.DataFrame(
        {
            "date": dates,
            "open": closes,
            "high": [value + 1 for value in closes],
            "low": [value - 1 for value in closes],
            "close": closes,
            "volume": [1000] * len(closes),
            "amount": [10_000] * len(closes),
            "symbol": ["000001"] * len(closes),
        }
    )
    store = ParquetStore(tmp_path)
    store.save_daily("000001", df)

    result = BacktestRunner(store).run(
        BacktestConfig(
            symbol="000001",
            start_date="2024-01-01",
            end_date="2024-04-30",
            strategy=StrategyConfig(
                name="ma_cross",
                params={"short_window": 3, "long_window": 8, "position_size": 0.95},
            ),
        )
    )

    assert not result.equity_curve.empty
    assert "final_value" in result.metrics
    assert result.data_range == ("2024-01-01", "2024-04-09")


def test_closed_trade_uses_opening_history_for_return_and_size(tmp_path) -> None:
    closes = [20.0] * 10 + [10.0] * 10 + list(range(11, 41)) + list(range(39, 4, -1))
    dates = pd.date_range("2024-01-01", periods=len(closes), freq="D")
    df = pd.DataFrame(
        {
            "date": dates,
            "open": closes,
            "high": [value + 0.5 for value in closes],
            "low": [value - 0.5 for value in closes],
            "close": closes,
            "volume": [1000] * len(closes),
            "amount": [10_000] * len(closes),
            "symbol": ["000001"] * len(closes),
        }
    )
    store = ParquetStore(tmp_path)
    store.save_daily("000001", df)

    result = BacktestRunner(store).run(
        BacktestConfig(
            symbol="000001",
            start_date="2024-01-01",
            end_date="2024-12-31",
            strategy=StrategyConfig(
                name="ma_cross",
                params={"short_window": 3, "long_window": 8, "position_size": 0.5},
            ),
        )
    )

    assert len(result.trades) == 1
    trade = result.trades.iloc[0]
    assert trade["entry_value"] > 0
    assert trade["size"] > 0
    assert trade["return_pct"] != 0
    assert trade["return_pct"] == trade["pnl_comm"] / trade["entry_value"]


def test_ma_cross_trade_path_is_stable_before_modularization(tmp_path) -> None:
    closes = [20.0] * 10 + [10.0] * 10 + list(range(11, 41)) + list(range(39, 4, -1))
    dates = pd.date_range("2024-01-01", periods=len(closes), freq="D")
    frame = pd.DataFrame(
        {
            "date": dates,
            "open": closes,
            "high": [value + 0.5 for value in closes],
            "low": [value - 0.5 for value in closes],
            "close": closes,
            "volume": [1000] * len(closes),
            "amount": [10_000] * len(closes),
            "symbol": ["000001"] * len(closes),
        }
    )
    store = ParquetStore(tmp_path)
    store.save_daily("000001", frame)

    result = BacktestRunner(store).run(
        BacktestConfig(
            symbol="000001",
            start_date="2024-01-01",
            end_date="2024-12-31",
            commission=0.0,
            slippage=0.0,
            strategy=StrategyConfig(
                name="ma_cross",
                params={"short_window": 3, "long_window": 8, "position_size": 0.5},
            ),
        )
    )

    assert result.metrics["final_value"] == 204_535.0
    assert result.metrics["trade_count"] == 1.0
    trade = result.trades.iloc[0]
    assert trade["bar_open"] == 22
    assert trade["bar_close"] == 55
    assert trade["size"] == 4545.0
    assert trade["entry_value"] == 54_540.0
    assert trade["pnl_comm"] == 104_535.0


@pytest.mark.parametrize("symbol", ["000001", "sz.000001", "sz_000001"])
def test_backtest_runner_reads_market_lake_with_normalized_symbol(tmp_path, symbol) -> None:
    dates = pd.date_range("2024-01-01", periods=30, freq="D")
    closes = np.linspace(10.0, 20.0, len(dates))
    frame = pd.DataFrame(
        {
            "date": dates,
            "symbol": ["sz.000001"] * len(dates),
            "open": closes,
            "high": closes + 0.5,
            "low": closes - 0.5,
            "close": closes,
            "volume": [1000] * len(dates),
            "amount": closes * 1000,
            "trade_status": ["0"] + ["1"] * (len(dates) - 1),
            "pe_ttm": [10.0] * len(dates),
            "pb": [1.0] * len(dates),
            "roe": [10.0] * len(dates),
            "roe_pub_date": dates,
            "roe_stat_date": dates,
        }
    )
    root = tmp_path / "market"
    MarketParquetStore(root).replace_daily("sz.000001", frame)

    result = BacktestRunner().run(
        BacktestConfig(
            symbol=symbol,
            start_date="2024-01-01",
            end_date="2024-01-30",
            data_dir=root,
            strategy=StrategyConfig(
                name="ma_cross",
                params={"short_window": 3, "long_window": 8, "position_size": 0.5},
            ),
        )
    )

    assert result.data_range == ("2024-01-02", "2024-01-30")
    assert len(result.equity_curve) == 29


def test_backtest_runner_auto_falls_back_to_legacy_parquet_store(tmp_path) -> None:
    dates = pd.date_range("2024-01-01", periods=10, freq="D")
    closes = list(range(10, 20))
    ParquetStore(tmp_path).save_daily(
        "000001",
        pd.DataFrame(
            {
                "date": dates,
                "open": closes,
                "high": [value + 1 for value in closes],
                "low": [value - 1 for value in closes],
                "close": closes,
                "volume": [1000] * len(dates),
            }
        ),
    )

    result = BacktestRunner().run(
        BacktestConfig(
            symbol="000001",
            start_date="2024-01-01",
            end_date="2024-01-10",
            data_dir=tmp_path,
            strategy=StrategyConfig(
                name="ma_cross",
                params={"short_window": 2, "long_window": 3, "position_size": 0.5},
            ),
        )
    )

    assert result.data_range == ("2024-01-01", "2024-01-10")


def test_prepare_backtest_data_filters_bad_bars_and_deduplicates() -> None:
    frame = pd.DataFrame(
        {
            "date": ["2024-01-04", "2024-01-01", "2024-01-02", "2024-01-03", "2024-01-04"],
            "open": [13.0, 10.0, 11.0, 12.0, 14.0],
            "high": [14.0, 11.0, 12.0, 11.0, 15.0],
            "low": [12.0, 9.0, 10.0, 11.0, 13.0],
            "close": [13.5, 10.5, np.inf, 12.5, 14.5],
            "volume": [1000, 1000, 1000, 1000, 2000],
            "trade_status": ["1", "0", "1", "1", "1"],
        }
    )

    result = _prepare_backtest_data(frame)

    assert result["date"].dt.strftime("%Y-%m-%d").tolist() == ["2024-01-04"]
    assert result["volume"].tolist() == [2000]
