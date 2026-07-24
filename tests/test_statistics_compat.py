from __future__ import annotations

import pandas as pd

from quant_framework.analysis.statistics import bootstrap_confidence_interval, t_test_returns


def test_statistics_compatibility_functions_forward_to_implementations() -> None:
    returns = pd.Series([0.01, 0.02, -0.005, 0.03])

    t_test = t_test_returns(returns)
    bootstrap = bootstrap_confidence_interval(returns, n_resamples=1000, random_state=7)

    assert t_test.sample_size == 4
    assert bootstrap.n_resamples == 1000
