from __future__ import annotations

import sys
from types import SimpleNamespace

import pandas as pd

from quant_framework.data.acquisition import DAILY_COLUMNS, MarketParquetStore
from quant_framework.data.daily_update import update_daily_history
from quant_framework.data.market_repository import MarketDataRepository
from quant_framework.data.provider import AkshareDataProvider


def ohlc_frame(periods: int = 3) -> pd.DataFrame:
    return pd.DataFrame(
        {
            "date": pd.date_range("2026-07-01", periods=periods, freq="D"),
            "open": [10.0 + index for index in range(periods)],
            "high": [10.5 + index for index in range(periods)],
            "low": [9.5 + index for index in range(periods)],
            "close": [10.2 + index for index in range(periods)],
            "volume": [1_000.0 + index for index in range(periods)],
            "amount": [10_000.0 + index for index in range(periods)],
        }
    )


def test_akshare_provider_prefers_sina(monkeypatch) -> None:
    calls: list[str] = []
    eastmoney_calls: list[str] = []

    def eastmoney(**kwargs):
        eastmoney_calls.append(kwargs["symbol"])
        raise ConnectionError("blocked")

    def sina(**kwargs):
        calls.append(kwargs["symbol"])
        return ohlc_frame()

    monkeypatch.setitem(
        sys.modules,
        "akshare",
        SimpleNamespace(stock_zh_a_hist=eastmoney, stock_zh_a_daily=sina),
    )

    result = AkshareDataProvider().fetch_daily("600000", "2026-07-01", "2026-07-03")

    assert calls == ["sh600000"]
    assert eastmoney_calls == []
    assert list(result.columns) == [
        "date", "open", "high", "low", "close", "volume", "amount", "symbol"
    ]
    assert result["symbol"].eq("600000").all()


class FakeDailyProvider:
    def fetch_daily(self, symbol: str, start_date: str, end_date: str) -> pd.DataFrame:
        assert symbol == "600000"
        assert start_date == "2015-01-01"
        assert end_date == "2026-07-03"
        result = ohlc_frame()
        result["symbol"] = symbol
        return result


def test_daily_update_replaces_full_qfq_and_extends_point_in_time_factors(tmp_path) -> None:
    existing = ohlc_frame(periods=2)
    existing["symbol"] = "sh.600000"
    existing["trade_status"] = "1"
    for column in ("pe_ttm", "pb", "roe"):
        existing[column] = 1.0
    existing["roe_pub_date"] = pd.Timestamp("2026-07-01")
    existing["roe_stat_date"] = pd.Timestamp("2026-06-30")
    MarketParquetStore(tmp_path).replace_daily("sh.600000", existing.loc[:, DAILY_COLUMNS])

    result = update_daily_history(
        ["600000"],
        root=tmp_path,
        provider=FakeDailyProvider(),
        raw_price_provider=FakeDailyProvider(),
        end_date="2026-07-03",
    )
    saved = MarketDataRepository(tmp_path, refresh_catalog=False).load_daily("600000")

    assert result["status"] == "ok"
    assert result["items"][0]["adjustment"] == "qfq-full-replacement"
    assert result["items"][0]["factor_through"] == "2026-07-03"
    assert saved["date"].tolist() == list(pd.date_range("2026-07-01", "2026-07-03"))
    expected_pb = 1.0 * 12.2 / 11.2
    assert saved.loc[saved["date"] == pd.Timestamp("2026-07-03"), "pb"].item() == expected_pb
    assert saved.loc[saved["date"] == pd.Timestamp("2026-07-03"), "roe"].item() == 1.0


def test_daily_update_reports_stale_factors_without_raw_price_anchor(tmp_path) -> None:
    existing = ohlc_frame(periods=2)
    existing["symbol"] = "sh.600000"
    existing["trade_status"] = "1"
    existing["pe_ttm"] = [6.0, 6.1]
    existing["pb"] = [0.7, 0.8]
    existing["roe"] = [11.0, 11.0]
    existing["roe_pub_date"] = pd.Timestamp("2026-07-01")
    existing["roe_stat_date"] = pd.Timestamp("2026-06-30")
    MarketParquetStore(tmp_path).replace_daily(
        "sh.600000", existing.loc[:, DAILY_COLUMNS]
    )

    result = update_daily_history(
        ["600000"],
        root=tmp_path,
        provider=FakeDailyProvider(),
        end_date="2026-07-03",
    )
    saved = MarketDataRepository(tmp_path, refresh_catalog=False).load_daily("600000")

    assert result["status"] == "degraded"
    assert result["succeeded"] == 1
    assert saved["date"].max() == pd.Timestamp("2026-07-03")
    assert saved["symbol"].eq("sh.600000").all()
    assert saved.loc[saved["date"] == pd.Timestamp("2026-07-02"), "pb"].item() == 0.8
    assert pd.isna(
        saved.loc[saved["date"] == pd.Timestamp("2026-07-03"), "pb"].item()
    )
    assert saved.loc[saved["date"] == pd.Timestamp("2026-07-03"), "trade_status"].item() == "1"


def test_daily_update_reports_stale_when_required_session_is_missing(tmp_path) -> None:
    class LaggingProvider:
        def fetch_daily(self, symbol: str, start_date: str, end_date: str) -> pd.DataFrame:
            result = ohlc_frame(periods=2)
            result["symbol"] = symbol
            return result

    result = update_daily_history(
        ["600000"],
        root=tmp_path,
        provider=LaggingProvider(),
        end_date="2026-07-03",
    )

    assert result["status"] == "degraded"
    assert result["fresh"] == 0
    assert result["items"][0]["status"] == "stale"
    assert result["items"][0]["end_date"] == "2026-07-02"


def test_daily_update_retains_existing_suspension_rows(tmp_path) -> None:
    existing = ohlc_frame(periods=3)
    existing["symbol"] = "sh.600000"
    existing["trade_status"] = ["1", "0", "1"]
    for column in ("pe_ttm", "pb", "roe"):
        existing[column] = [1.0, 2.0, 3.0]
    existing["roe_pub_date"] = pd.Timestamp("2026-07-01")
    existing["roe_stat_date"] = pd.Timestamp("2026-06-30")
    MarketParquetStore(tmp_path).replace_daily(
        "sh.600000", existing.loc[:, DAILY_COLUMNS]
    )

    class SuspensionOmittingProvider:
        def fetch_daily(self, symbol: str, start_date: str, end_date: str) -> pd.DataFrame:
            result = ohlc_frame(periods=3).iloc[[0, 2]].copy()
            result["symbol"] = symbol
            return result

    result = update_daily_history(
        ["600000"],
        root=tmp_path,
        provider=SuspensionOmittingProvider(),
        end_date="2026-07-03",
    )
    saved = MarketDataRepository(tmp_path, refresh_catalog=False).load_daily("600000")

    suspended = saved.loc[saved["date"] == pd.Timestamp("2026-07-02")]
    assert result["status"] == "ok"
    assert len(saved) == 3
    assert suspended["trade_status"].item() == "0"
