"""Backtrader broker configuration kept outside strategy logic."""

from __future__ import annotations

import math
from typing import Any


def configure_backtest_broker(
    broker: Any,
    *,
    cash: float,
    commission: float,
    slippage: float,
) -> None:
    """Apply validated capital and transaction-cost assumptions."""

    if not math.isfinite(cash) or cash <= 0:
        raise ValueError("cash must be positive.")
    if not math.isfinite(commission) or commission < 0:
        raise ValueError("commission must be non-negative.")
    if not math.isfinite(slippage) or slippage < 0:
        raise ValueError("slippage must be non-negative.")
    broker.setcash(cash)
    broker.setcommission(commission=commission)
    broker.set_slippage_perc(slippage)
