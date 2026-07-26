from __future__ import annotations

import importlib.util
from pathlib import Path

import pandas as pd


_SPEC = importlib.util.spec_from_file_location(
    "data_scanner",
    Path(__file__).resolve().parents[1] / "data_scanner.py",
)
assert _SPEC is not None and _SPEC.loader is not None
_MODULE = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(_MODULE)
clean_for_backtrader = _MODULE.clean_for_backtrader


def test_roe_is_not_visible_before_publication_date() -> None:
    dates = pd.date_range("2023-04-24", "2023-04-27", freq="D")
    daily = pd.DataFrame(
        {
            "date": dates,
            "code": ["sh.600000"] * len(dates),
            "open": [10.0] * len(dates),
            "high": [10.5] * len(dates),
            "low": [9.5] * len(dates),
            "close": [10.0] * len(dates),
            "volume": [1000] * len(dates),
            "peTTM": [5.0] * len(dates),
            "pbMRQ": [0.8] * len(dates),
        }
    )
    roe = pd.DataFrame(
        {
            "pubDate": [pd.Timestamp("2023-04-26")],
            "statDate": [pd.Timestamp("2023-03-31")],
            "roe": [12.0],
        }
    )

    cleaned = clean_for_backtrader(daily, roe)

    assert cleaned.loc[cleaned["date"] < "2023-04-26", "roe"].isna().all()
    assert cleaned.loc[cleaned["date"] >= "2023-04-26", "roe"].tolist() == [12.0, 12.0]
