"""Configuration objects shared across the framework."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml


@dataclass(frozen=True)
class StrategyConfig:
    """Strategy name and its parameter dictionary."""

    name: str
    params: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.name:
            raise ValueError("Strategy name must not be empty.")


@dataclass(frozen=True)
class PortfolioConfig:
    """Position allocator name and its parameters."""

    name: str
    params: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.name:
            raise ValueError("Portfolio allocator name must not be empty.")


@dataclass(frozen=True)
class BacktestConfig:
    """Inputs needed to run a single-symbol daily backtest."""

    symbol: str
    start_date: str
    end_date: str
    cash: float = 100_000.0
    commission: float = 0.0003
    slippage: float = 0.0001
    strategy: StrategyConfig = field(
        default_factory=lambda: StrategyConfig(
            name="ma_cross",
            params={"short_window": 20, "long_window": 60, "position_size": 0.95},
        )
    )
    portfolio: PortfolioConfig | None = None
    data_dir: Path = Path("data/market")


@dataclass(frozen=True)
class BacktestResult:
    """Normalized result returned by backtest runners."""

    equity_curve: Any
    trades: Any
    metrics: dict[str, float]
    params: dict[str, Any]
    data_range: tuple[str, str]


def load_backtest_config(path: str | Path) -> BacktestConfig:
    """Load a backtest composition from YAML."""

    config_path = Path(path)
    with config_path.open("r", encoding="utf-8") as handle:
        raw = yaml.safe_load(handle) or {}
    if not isinstance(raw, dict):
        raise ValueError("Backtest configuration must be a mapping.")

    strategy_raw = _mapping(raw.get("strategy"), "strategy")
    execution_raw = _mapping(raw.get("execution", {}), "execution")
    portfolio_value = raw.get("portfolio")
    portfolio = None
    if portfolio_value is not None:
        portfolio_raw = _mapping(portfolio_value, "portfolio")
        portfolio = PortfolioConfig(
            name=str(portfolio_raw.get("name", "")),
            params=dict(_mapping(portfolio_raw.get("params", {}), "portfolio.params")),
        )

    return BacktestConfig(
        symbol=str(raw.get("symbol", "")),
        start_date=str(raw.get("start_date", "")),
        end_date=str(raw.get("end_date", "")),
        cash=float(execution_raw.get("cash", raw.get("cash", 100_000.0))),
        commission=float(execution_raw.get("commission", raw.get("commission", 0.0003))),
        slippage=float(execution_raw.get("slippage", raw.get("slippage", 0.0001))),
        strategy=StrategyConfig(
            name=str(strategy_raw.get("name", "")),
            params=dict(_mapping(strategy_raw.get("params", {}), "strategy.params")),
        ),
        portfolio=portfolio,
        data_dir=Path(raw.get("data_dir", "data/market")),
    )


def _mapping(value: Any, field_name: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError(f"{field_name} must be a mapping.")
    return value
