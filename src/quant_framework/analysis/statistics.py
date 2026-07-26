"""Compatibility entry points for statistical validation methods."""

from __future__ import annotations

from collections.abc import Iterable

import pandas as pd

from quant_framework.analysis.stats_validator import (
    BootstrapResult,
    TTestResult,
    bootstrap_mean_confidence_interval,
    extract_trade_returns,
    one_sample_t_test,
)


def t_test_returns(returns: pd.Series | Iterable[float], alpha: float = 0.05) -> TTestResult:
    """Run the maintained one-sample return t-test implementation."""

    return one_sample_t_test(extract_trade_returns(returns), alpha=alpha)


def bootstrap_confidence_interval(
    returns: pd.Series | Iterable[float],
    n_resamples: int = 1000,
    confidence_level: float = 0.95,
    random_state: int | None = 42,
) -> BootstrapResult:
    """Run the maintained bootstrap mean confidence interval implementation."""

    return bootstrap_mean_confidence_interval(
        extract_trade_returns(returns),
        n_resamples=n_resamples,
        confidence_level=confidence_level,
        random_state=random_state,
    )
