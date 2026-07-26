from __future__ import annotations

from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
import time

import pandas as pd
import pytest

from quant_framework.data.acquisition import (
    AcquisitionCheckpoint,
    AcquisitionConfig,
    MarketParquetStore,
    ProviderError,
    QualityError,
    SharedRequestRateLimiter,
    normalize_daily,
    normalize_security_master,
    run_acquisition,
    select_pilot,
    universe_as_of,
    validate_daily,
)
from quant_framework.data.market_repository import MarketDataRepository


def _raw_master() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "code": ["sh.600000", "sz.000001", "sh.900901", "sz.200002", "bj.430047", "sh.000001"],
            "code_name": ["浦发银行", "平安银行", "B股", "B股", "北交所", "指数"],
            "ipoDate": ["1999-11-10", "1991-04-03", "1992-02-21", "1992-02-28", "2014-01-24", "1990-12-19"],
            "outDate": ["", "2023-04-01", "", "", "", ""],
            "type": ["1", "1", "1", "1", "1", "2"],
            "status": ["1", "0", "1", "1", "1", "1"],
        }
    )


def _daily(symbol: str = "sh.600000") -> pd.DataFrame:
    return pd.DataFrame(
        {
            "date": ["2023-04-24", "2023-04-25", "2023-04-26", "2023-04-27"],
            "code": [symbol] * 4,
            "open": ["10", "", "11", "12"],
            "high": ["11", "", "12", "13"],
            "low": ["9", "", "10", "11"],
            "close": ["10.5", "", "11.5", "12.5"],
            "volume": ["100", "0", "120", "130"],
            "amount": ["1000", "0", "1300", "1500"],
            "tradestatus": ["1", "0", "1", "1"],
            "peTTM": ["5", "", "", "6"],
            "pbMRQ": ["0.8", "", "", "0.9"],
        }
    )


def test_security_master_filters_to_shenzhen_and_shanghai_a_shares() -> None:
    master = normalize_security_master(_raw_master())

    assert master["symbol"].tolist() == ["sh.600000", "sz.000001"]
    assert master.loc[master["symbol"] == "sz.000001", "status"].item() == "0"


def test_acquisition_config_rejects_negative_request_delay() -> None:
    with pytest.raises(ValueError, match="request_delay"):
        AcquisitionConfig(request_delay=-0.1)


def test_shared_rate_limiter_caps_aggregate_thread_request_rate(tmp_path: Path) -> None:
    path = tmp_path / "state.sqlite3"
    first = SharedRequestRateLimiter(path, interval=0.03)
    second = SharedRequestRateLimiter(path, interval=0.03)
    limiters = [first, second] * 3

    started = time.monotonic()
    with ThreadPoolExecutor(max_workers=6) as executor:
        list(executor.map(lambda limiter: limiter.wait(), limiters))
    elapsed = time.monotonic() - started

    first.close()
    second.close()
    assert elapsed >= 0.12


def test_point_in_time_universe_uses_ipo_and_delisting_dates_inclusively() -> None:
    master = normalize_security_master(_raw_master())

    assert universe_as_of(master, "2023-04-01")["symbol"].tolist() == ["sh.600000", "sz.000001"]
    assert universe_as_of(master, "2023-04-02")["symbol"].tolist() == ["sh.600000"]


def test_config_rejects_an_inverted_date_range() -> None:
    with pytest.raises(ValueError, match="end_date"):
        AcquisitionConfig(start_date="2024-01-02", end_date="2024-01-01")


def test_daily_normalization_preserves_suspensions_and_prevents_lookahead() -> None:
    profit = pd.DataFrame(
        {
            "pubDate": ["2022-10-30", "2023-04-26"],
            "statDate": ["2022-09-30", "2023-03-31"],
            "roeAvg": ["0.08", "0.12"],
        }
    )

    result = normalize_daily(_daily(), "sh.600000", profit)

    assert len(result) == 4
    assert pd.isna(result.loc[1, "open"])
    assert result.loc[1, "trade_status"] == "0"
    assert result["pe_ttm"].tolist() == [5.0, 5.0, 5.0, 6.0]
    assert result["roe"].tolist() == [8.0, 8.0, 12.0, 12.0]
    assert result["roe_pub_date"].dt.strftime("%Y-%m-%d").tolist() == [
        "2022-10-30", "2022-10-30", "2023-04-26", "2023-04-26"
    ]
    assert validate_daily(result, symbol="sh.600000")["suspended_rows"] == 1


def test_quality_validation_rejects_invalid_price_relationship() -> None:
    result = normalize_daily(_daily(), "sh.600000")
    result.loc[0, "high"] = 8.0

    with pytest.raises(QualityError, match="OHLC"):
        validate_daily(result)


def test_atomic_replace_does_not_destroy_previous_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store = MarketParquetStore(tmp_path)
    original = normalize_daily(_daily(), "sh.600000")
    path = store.replace_daily("sh.600000", original)
    original_bytes = path.read_bytes()

    def fail_write(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("disk error")

    monkeypatch.setattr(pd.DataFrame, "to_parquet", fail_write)
    with pytest.raises(RuntimeError, match="disk error"):
        store.replace_daily("sh.600000", original.iloc[:2])

    assert path.read_bytes() == original_bytes


def test_checkpoint_resumes_interrupted_tasks_and_classifies_quarters(tmp_path: Path) -> None:
    config = AcquisitionConfig(
        start_date="2020-01-01", end_date="2020-12-31", data_dir=tmp_path,
        output_dir=tmp_path / "reports", resume=True,
    )
    checkpoint = AcquisitionCheckpoint(tmp_path / "state.sqlite3")
    run_id = checkpoint.begin(config, "2020-12-31", ["sh.600000"])
    checkpoint.mark_symbol(run_id, "sh.600000", "running")
    checkpoint.mark_quarter(run_id, "sh.600000", 2020, 1, "no_data")

    resumed_id = checkpoint.begin(config, "2020-12-31", ["sh.600000"])

    assert resumed_id == run_id
    assert checkpoint.eligible_symbols(run_id, retry_failed=False) == ["sh.600000"]
    assert checkpoint.counts(run_id) == {"retry": 1}
    checkpoint.close()


def test_checkpoint_resume_extends_completed_pilot_without_redownloading_successes(tmp_path: Path) -> None:
    config = AcquisitionConfig(
        start_date="2020-01-01", end_date="2020-12-31", data_dir=tmp_path,
        output_dir=tmp_path / "reports", resume=True,
    )
    checkpoint = AcquisitionCheckpoint(tmp_path / "state.sqlite3")
    run_id = checkpoint.begin(config, "2020-12-31", ["sh.600000"])
    checkpoint.mark_symbol(run_id, "sh.600000", "success")
    checkpoint.finish(run_id, "complete")

    resumed_id = checkpoint.begin(config, "2020-12-31", ["sh.600000", "sz.000001"])

    assert resumed_id == run_id
    assert checkpoint.eligible_symbols(run_id, retry_failed=False) == ["sz.000001"]
    assert checkpoint.counts(run_id) == {"pending": 1, "success": 1}
    checkpoint.close()


def test_checkpoint_round_trips_quarter_payload_for_resume(tmp_path: Path) -> None:
    config = AcquisitionConfig(
        start_date="2020-01-01", end_date="2020-12-31", data_dir=tmp_path,
        output_dir=tmp_path / "reports",
    )
    checkpoint = AcquisitionCheckpoint(tmp_path / "state.sqlite3")
    run_id = checkpoint.begin(config, "2020-12-31", ["sh.600000"])
    payload = pd.DataFrame(
        {"pubDate": ["2020-04-30"], "statDate": ["2020-03-31"], "roeAvg": ["0.12"]}
    )
    checkpoint.mark_quarter(
        run_id,
        "sh.600000",
        2020,
        1,
        "success",
        payload_json=payload.to_json(orient="records"),
    )

    cached = checkpoint.cached_quarters(run_id, "sh.600000")

    assert cached[(2020, 1)].to_dict("records") == payload.to_dict("records")
    checkpoint.close()


def test_pilot_selection_is_deterministic_and_covers_key_categories() -> None:
    master = pd.DataFrame(
        {
            "symbol": ["sh.600000", "sh.688001", "sz.300001", "sz.001001", "sh.600001"],
            "name": ["long", "star", "gem", "recent", "delisted"],
            "ipo_date": pd.to_datetime(["1999-01-01", "2019-01-01", "2010-01-01", "2025-01-01", "2000-01-01"]),
            "out_date": pd.to_datetime([None, None, None, None, "2020-01-01"]),
            "status": ["1", "1", "1", "1", "0"],
            "type": ["1"] * 5,
        }
    )

    first = select_pilot(master, 5)

    assert first == select_pilot(master.sample(frac=1, random_state=4), 5)
    assert {"sh.688001", "sz.300001", "sz.001001", "sh.600001"}.issubset(first)


class FakeProvider:
    def __init__(self) -> None:
        self.daily_attempts = 0

    def latest_trading_date(self) -> str:
        return "2023-04-27"

    def fetch_security_master(self) -> pd.DataFrame:
        result = _raw_master().iloc[:2].copy()
        result["outDate"] = ""
        return result

    def fetch_daily(self, symbol: str, start_date: str, end_date: str) -> pd.DataFrame:
        self.daily_attempts += 1
        if self.daily_attempts == 1:
            raise ProviderError("temporary transport error")
        return _daily(symbol)

    def fetch_profit_quarter(self, symbol: str, year: int, quarter: int) -> pd.DataFrame:
        if (year, quarter) == (2023, 1):
            return pd.DataFrame({"pubDate": ["2023-04-26"], "statDate": ["2023-03-31"], "roeAvg": ["0.12"]})
        return pd.DataFrame()


def test_orchestrator_runs_pilot_then_full_set_with_retry_and_report(tmp_path: Path) -> None:
    provider = FakeProvider()
    config = AcquisitionConfig(
        start_date="2023-04-24", end_date="auto", pilot_size=1, workers=2,
        data_dir=tmp_path / "market", output_dir=tmp_path / "reports", retry_backoff=0,
    )

    result = run_acquisition(config, provider)

    assert result.exit_code == 0
    assert int(result) == 0
    assert result.counts == {"success": 2}
    assert result.report_path.exists()
    assert provider.daily_attempts == 3
    assert len(list((config.data_dir / "valuation_daily").glob("*.parquet"))) == 2
    assert (config.data_dir / "market.duckdb").exists()


def test_duckdb_repository_queries_both_lake_and_direct_daily_roots(tmp_path: Path) -> None:
    pytest.importorskip("duckdb")
    root = tmp_path / "market"
    store = MarketParquetStore(root)
    master = normalize_security_master(_raw_master())
    store.replace_master(master)
    store.replace_daily("sz.000001", normalize_daily(_daily("sz.000001"), "sz.000001"))

    lake_repository = MarketDataRepository(root)
    direct_repository = MarketDataRepository(root / "valuation_daily")

    assert lake_repository.list_symbols(limit=1) == ["sz.000001"]
    assert lake_repository.universe_as_of("2023-04-02")["symbol"].tolist() == ["sh.600000"]
    assert direct_repository.load_daily("000001", "2023-04-26")["date"].dt.strftime("%Y-%m-%d").tolist() == [
        "2023-04-26", "2023-04-27"
    ]
