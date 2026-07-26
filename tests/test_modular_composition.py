from __future__ import annotations

from pathlib import Path

import pandas as pd

from quant_framework.backtest import BacktestRunner
from quant_framework.cli.main import main
from quant_framework.config import (
    BacktestConfig,
    BacktestResult,
    PortfolioConfig,
    StrategyConfig,
    load_backtest_config,
)
from quant_framework.data.store import ParquetStore
from quant_framework.portfolio import AtrRiskAllocator, FixedFractionAllocator, PositionContext
from quant_framework.strategies import STRATEGY_REGISTRY


def test_yaml_composes_strategy_portfolio_and_execution(tmp_path) -> None:
    path = tmp_path / "backtest.yaml"
    path.write_text(
        """
symbol: "000001"
start_date: "2024-01-01"
end_date: "2024-12-31"
data_dir: "custom/daily"
execution:
  cash: 250000
  commission: 0.0005
  slippage: 0.0002
strategy:
  name: "ma_cross"
  params:
    short_window: 5
    long_window: 20
portfolio:
  name: "fixed_fraction"
  params:
    fraction: 0.4
""".strip(),
        encoding="utf-8",
    )

    config = load_backtest_config(path)

    assert config.strategy == StrategyConfig(
        name="ma_cross",
        params={"short_window": 5, "long_window": 20},
    )
    assert config.portfolio == PortfolioConfig(
        name="fixed_fraction",
        params={"fraction": 0.4},
    )
    assert config.cash == 250_000
    assert config.commission == 0.0005
    assert config.slippage == 0.0002
    assert str(config.data_dir) == "custom/daily"


def test_backtest_config_defaults_to_market_lake(tmp_path) -> None:
    config_path = tmp_path / "backtest.yaml"
    config_path.write_text(
        """
symbol: "000001"
start_date: "2024-01-01"
end_date: "2024-12-31"
strategy:
  name: "ma_cross"
""".strip(),
        encoding="utf-8",
    )

    assert BacktestConfig("000001", "2024-01-01", "2024-12-31").data_dir == Path(
        "data/market"
    )
    assert load_backtest_config(config_path).data_dir == Path("data/market")


def test_registered_strategy_and_allocator_can_be_replaced_independently(tmp_path) -> None:
    closes = [20.0] * 10 + [10.0] * 10 + list(range(11, 41)) + list(range(39, 4, -1))
    dates = pd.date_range("2024-01-01", periods=len(closes), freq="D")
    store = ParquetStore(tmp_path)
    store.save_daily(
        "000001",
        pd.DataFrame(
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
        ),
    )

    result = BacktestRunner(store).run(
        BacktestConfig(
            symbol="000001",
            start_date="2024-01-01",
            end_date="2024-12-31",
            commission=0.0,
            slippage=0.0,
            strategy=StrategyConfig(
                name="ma_cross",
                params={"short_window": 3, "long_window": 8},
            ),
            portfolio=PortfolioConfig(
                name="fixed_fraction",
                params={"fraction": 0.25},
            ),
        )
    )

    assert STRATEGY_REGISTRY.resolve("ma_cross").strategy_class.__name__ == (
        "MovingAverageCrossStrategy"
    )
    assert result.trades.iloc[0]["size"] == 2272.0


def test_allocators_use_only_portfolio_context() -> None:
    fixed = FixedFractionAllocator(fraction=0.5)
    atr_risk = AtrRiskAllocator(risk_fraction=0.01)
    context = PositionContext(cash=50_000, equity=100_000, price=20, volatility=2)

    assert fixed.allocate(context) == 1250
    assert atr_risk.allocate(context) == 500


def test_config_cli_uses_loaded_symbol_for_output_names(tmp_path, monkeypatch) -> None:
    config_path = tmp_path / "backtest.yaml"
    config_path.write_text(
        """
symbol: "000001"
start_date: "2024-01-01"
end_date: "2024-12-31"
strategy:
  name: "ma_cross"
""".strip(),
        encoding="utf-8",
    )
    result = BacktestResult(
        equity_curve=pd.DataFrame([{"date": "2024-01-01", "equity": 100_000.0}]),
        trades=pd.DataFrame(),
        metrics={"final_value": 100_000.0},
        params={},
        data_range=("2024-01-01", "2024-01-01"),
    )
    monkeypatch.setattr(BacktestRunner, "run", lambda self, config: result)
    output_dir = tmp_path / "outputs"

    exit_code = main(
        ["backtest", "--config", str(config_path), "--output-dir", str(output_dir)]
    )

    assert exit_code == 0
    assert (output_dir / "000001_equity.csv").is_file()
    assert (output_dir / "000001_trades.csv").is_file()
    assert (output_dir / "000001_metrics.csv").is_file()
    assert not (output_dir / "None_equity.csv").exists()


def test_cli_backtest_defaults_to_market_lake(tmp_path, monkeypatch) -> None:
    captured = {}
    result = BacktestResult(
        equity_curve=pd.DataFrame([{"date": "2024-01-01", "equity": 100_000.0}]),
        trades=pd.DataFrame(),
        metrics={"final_value": 100_000.0},
        params={},
        data_range=("2024-01-01", "2024-01-01"),
    )

    def fake_run(self, config):
        captured["config"] = config
        return result

    monkeypatch.setattr(BacktestRunner, "run", fake_run)

    exit_code = main(
        [
            "backtest",
            "--symbol",
            "000001",
            "--start-date",
            "2024-01-01",
            "--end-date",
            "2024-12-31",
            "--output-dir",
            str(tmp_path / "outputs"),
        ]
    )

    assert exit_code == 0
    assert captured["config"].data_dir == Path("data/market")
