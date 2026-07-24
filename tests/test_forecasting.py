from __future__ import annotations

import asyncio
import csv
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from quant_framework.dashboard import QuoteSnapshot, SignalSnapshot, create_app
from quant_framework.dashboard.app import _forecast_loop
from quant_framework.dashboard.repository import DashboardRepository
from quant_framework.dashboard.service import DashboardService
from quant_framework.forecasting.engine import (
    AutoForecastEngine,
    BaselineForecastEngine,
    EngineOutput,
)
from quant_framework.forecasting.service import DailyForecastCoordinator
from quant_framework.trading_calendar import latest_completed_trading_day


class FrameRepository:
    def __init__(self, frame: pd.DataFrame) -> None:
        self.frame = frame

    def load_daily(self, code: str) -> pd.DataFrame:
        assert code in {"000001", "sz.000001"}
        return self.frame.copy()


class FakeHistory:
    def __init__(self, frame: pd.DataFrame) -> None:
        self.repository = FrameRepository(frame)


class RecordingEngine:
    engine_name = "fake"
    model_name = "deterministic-test-model"
    model_revision = "test-v1"

    def __init__(self, predicted_return: float = 0.03) -> None:
        self.predicted_return = predicted_return
        self.frames: list[pd.DataFrame] = []
        self.future_dates: list[pd.DatetimeIndex] = []

    def predict(self, frame: pd.DataFrame, future_dates: pd.DatetimeIndex) -> EngineOutput:
        self.frames.append(frame.copy())
        self.future_dates.append(future_dates.copy())
        last_close = float(frame["close"].iloc[-1])
        closes = [
            last_close * (1 + self.predicted_return * step / len(future_dates))
            for step in range(1, len(future_dates) + 1)
        ]
        points = pd.DataFrame(
            {
                "open": closes,
                "high": [value * 1.01 for value in closes],
                "low": [value * 0.99 for value in closes],
                "close": closes,
                "volume": [1_000.0] * len(future_dates),
                "amount": [value * 1_000 for value in closes],
            },
            index=future_dates,
        )
        return EngineOutput(
            points=points,
            engine=self.engine_name,
            model=self.model_name,
            model_revision=self.model_revision,
            status="ready",
        )


class FakeProvider:
    def fetch_quotes(self) -> list[QuoteSnapshot]:
        raise AssertionError("forecast API tests must not access a market-data network")


class MissingKronosEngine:
    engine_name = "kronos"
    model_name = "missing-test-model"
    model_revision = "missing"

    def predict(self, frame: pd.DataFrame, future_dates: pd.DatetimeIndex) -> EngineOutput:
        raise RuntimeError("Kronos dependencies are not installed")


class FailOnceKronosEngine(RecordingEngine):
    engine_name = "kronos"
    model_name = "retry-test-model"
    model_revision = "retry-v1"

    def __init__(self) -> None:
        super().__init__()
        self.calls = 0

    def predict(self, frame: pd.DataFrame, future_dates: pd.DatetimeIndex) -> EngineOutput:
        self.calls += 1
        if self.calls == 1:
            raise RuntimeError("temporary model failure")
        return super().predict(frame, future_dates)


def market_frame(end: str = "2026-07-21", periods: int = 90) -> pd.DataFrame:
    dates = pd.bdate_range(end=end, periods=periods)
    closes = pd.Series(range(100, 100 + periods), dtype=float) / 10
    return pd.DataFrame(
        {
            "date": dates,
            "symbol": ["sz.000001"] * periods,
            "open": closes - 0.05,
            "high": closes + 0.1,
            "low": closes - 0.1,
            "close": closes,
            "volume": [1_000.0 + index for index in range(periods)],
            "amount": [10_000.0 + index for index in range(periods)],
            "trade_status": [1] * periods,
        }
    )


def fresh_quote(*, stale: bool = False) -> QuoteSnapshot:
    return QuoteSnapshot(
        code="000001",
        name="平安银行",
        price=13.9,
        previous_close=13.8,
        change=0.1,
        change_pct=0.72,
        source="fake",
        quote_time="2026-07-21T15:00:00+08:00",
        received_at="2026-07-21T15:00:01+08:00",
        market_status="closed",
        is_stale=stale,
    )


def seed_market_state(repository: DashboardRepository, *, stale: bool = False) -> None:
    repository.replace_quotes([fresh_quote(stale=stale)])
    repository.replace_signals(
        [
            SignalSnapshot(
                code="000001",
                action="BUY",
                reason="test signal",
                history_date="2026-07-21",
                calculated_at="2026-07-21T15:00:01+08:00",
                risk_status="OK",
            )
        ]
    )


def coordinator_for(
    tmp_path: Path,
    frame: pd.DataFrame,
    engine: RecordingEngine,
) -> tuple[DailyForecastCoordinator, DashboardRepository]:
    repository = DashboardRepository(tmp_path / "dashboard.sqlite3")
    seed_market_state(repository)
    coordinator = DailyForecastCoordinator(
        repository,
        FakeHistory(frame),
        engine=engine,
        now=datetime.fromisoformat("2026-07-22T10:00:00+08:00"),
    )
    return coordinator, repository


def write_history(root: Path, frame: pd.DataFrame) -> None:
    root.mkdir(parents=True, exist_ok=True)
    path = root / "sz_000001.csv"
    fieldnames = [
        "date",
        "symbol",
        "open",
        "high",
        "low",
        "close",
        "volume",
        "amount",
        "trade_status",
        "pb",
        "roe",
    ]
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        for row in frame.to_dict("records"):
            writer.writerow(
                {
                    **row,
                    "date": pd.Timestamp(row["date"]).date().isoformat(),
                    "pb": 1.0,
                    "roe": 12.0,
                }
            )
    parquet = frame.copy()
    parquet["date"] = pd.to_datetime(parquet["date"])
    parquet.to_parquet(root / "sz_000001.parquet", index=False)


def test_auto_engine_without_kronos_uses_deterministic_baseline() -> None:
    frame = market_frame(periods=64)
    future_dates = pd.bdate_range("2026-07-22", periods=5)

    baseline_first = BaselineForecastEngine().predict(frame, future_dates)
    baseline_second = BaselineForecastEngine().predict(frame, future_dates)
    automatic = AutoForecastEngine(primary=MissingKronosEngine()).predict(frame, future_dates)

    pd.testing.assert_frame_equal(baseline_first.points, baseline_second.points)
    assert baseline_first.status == "degraded"
    assert baseline_first.engine == "baseline"
    assert automatic.status == "degraded"
    assert automatic.engine == "baseline"
    assert "Kronos unavailable" in str(automatic.detail)
    pd.testing.assert_frame_equal(automatic.points, baseline_first.points)


def test_as_of_excludes_future_rows_and_cache_ignores_future_mutations(tmp_path: Path) -> None:
    frame = market_frame()
    sentinel = frame.iloc[-1].copy()
    sentinel["date"] = pd.Timestamp("2026-07-22")
    sentinel["close"] = 99_999.0
    frame = pd.concat([frame, sentinel.to_frame().T], ignore_index=True)
    engine = RecordingEngine()
    coordinator, _ = coordinator_for(tmp_path, frame, engine)

    first = coordinator.refresh(
        codes=["000001"], horizon=3, lookback=64, as_of="2026-07-21"
    )
    coordinator.history.repository.frame.loc[
        coordinator.history.repository.frame["date"] > pd.Timestamp("2026-07-21"), "close"
    ] = 1.0
    second = coordinator.refresh(
        codes=["000001"], horizon=3, lookback=64, as_of="2026-07-21"
    )

    assert first["status"] == "ok"
    assert second["status"] == "ok"
    assert len(engine.frames) == 1
    assert pd.to_datetime(engine.frames[0]["date"]).max() == pd.Timestamp("2026-07-21")
    assert all(date > pd.Timestamp("2026-07-21") for date in engine.future_dates[0])
    assert first["items"][0]["forecast"]["cache_hit"] is False
    assert second["items"][0]["forecast"]["cache_hit"] is True


def test_cache_retains_separate_daily_snapshots(tmp_path: Path) -> None:
    engine = RecordingEngine()
    coordinator, _ = coordinator_for(tmp_path, market_frame(), engine)

    monday = coordinator.refresh(
        codes=["000001"], horizon=3, lookback=64, as_of="2026-07-20"
    )
    tuesday = coordinator.refresh(
        codes=["000001"], horizon=3, lookback=64, as_of="2026-07-21"
    )
    monday_snapshot = coordinator.recommendation_for("000001", as_of="2026-07-20")

    assert monday["items"][0]["forecast"]["data_as_of"] == "2026-07-20"
    assert tuesday["items"][0]["forecast"]["data_as_of"] == "2026-07-21"
    assert monday_snapshot is not None
    assert monday_snapshot["forecast"]["data_as_of"] == "2026-07-20"
    assert len(engine.frames) == 2


def test_stale_history_suppresses_action(tmp_path: Path) -> None:
    engine = RecordingEngine()
    coordinator, _ = coordinator_for(
        tmp_path,
        market_frame(end="2026-07-17"),
        engine,
    )

    refreshed = coordinator.refresh(
        codes=["000001"], horizon=3, lookback=64, as_of="2026-07-21"
    )
    recommendation = refreshed["items"][0]

    assert recommendation["action"] == "NO_DATA"
    assert "STALE_HISTORY" in recommendation["risk_flags"]
    assert recommendation["forecast"]["status"] == "stale"


def test_forecast_api_contract_uses_injected_engine_without_network(tmp_path: Path) -> None:
    history_dir = tmp_path / "market" / "valuation_daily"
    write_history(history_dir, market_frame())
    engine = RecordingEngine()
    app = create_app(
        database_path=tmp_path / "dashboard.sqlite3",
        provider=FakeProvider(),
        history_dir=history_dir,
        outputs_dir=tmp_path / "outputs",
        static_dir=tmp_path / "missing-static",
        auto_refresh=False,
        forecast_engine=engine,
    )
    seed_market_state(app.state.dashboard_service.repository)

    with TestClient(app) as client:
        refreshed = client.post(
            "/api/forecasts/refresh",
            json={
                "codes": ["000001"],
                "horizon": 3,
                "lookback": 64,
                "as_of": "2026-07-21",
            },
        )
        recommendations = client.get(
            "/api/recommendations", params={"as_of": "2026-07-21"}
        )
        detail = client.get("/api/stocks/000001", params={"as_of": "2026-07-21"})

    assert refreshed.status_code == 200
    assert refreshed.json()["status"] in {"ok", "degraded"}
    assert refreshed.json()["count"] == 1
    assert recommendations.status_code == 200
    body = recommendations.json()
    assert body["total"] == 1
    assert {"items", "total", "updated_at", "summary", "model"} <= body.keys()

    recommendation = body["items"][0]
    assert {
        "code",
        "name",
        "action",
        "score",
        "confidence",
        "reason",
        "risk_flags",
        "current_price",
        "signal",
        "forecast",
    } <= recommendation.keys()
    assert {
        "status",
        "engine",
        "model",
        "model_revision",
        "data_as_of",
        "generated_at",
        "horizon",
        "lookback",
        "predicted_return_pct",
        "predicted_volatility_pct",
        "cache_hit",
        "points",
    } <= recommendation["forecast"].keys()
    assert len(recommendation["forecast"]["points"]) == 3
    assert detail.status_code == 200
    assert detail.json()["recommendation"]["code"] == "000001"
    assert len(engine.frames) == 1


def test_historical_recommendation_keeps_snapshot_signal(tmp_path: Path) -> None:
    engine = RecordingEngine(predicted_return=0.05)
    coordinator, repository = coordinator_for(tmp_path, market_frame(), engine)
    coordinator.refresh(codes=["000001"], horizon=3, lookback=64)
    before = coordinator.recommendation_for("000001", as_of="2026-07-21")

    repository.replace_signals(
        [
            SignalSnapshot(
                code="000001",
                action="SELL",
                reason="future signal",
                history_date="2026-07-22",
                risk_status="OK",
            )
        ]
    )
    after = coordinator.recommendation_for("000001", as_of="2026-07-21")

    assert before is not None and after is not None
    assert before["action"] == after["action"]
    assert before["score"] == after["score"]
    assert before["signal"] == after["signal"] == "BUY"


def test_historical_snapshot_excludes_observations_after_data_as_of(tmp_path: Path) -> None:
    engine = RecordingEngine(predicted_return=0.05)
    coordinator, repository = coordinator_for(tmp_path, market_frame(), engine)
    repository.replace_quotes(
        [
            replace(
                fresh_quote(),
                quote_time="2026-07-22T09:45:00+08:00",
            )
        ]
    )
    repository.replace_signals(
        [
            SignalSnapshot(
                code="000001",
                action="BUY",
                reason="future observation",
                history_date="2026-07-21",
                calculated_at="2026-07-22T09:45:01+08:00",
                risk_status="OK",
            )
        ]
    )

    coordinator.refresh(codes=["000001"], horizon=3, lookback=64)
    historical = coordinator.recommendation_for("000001", as_of="2026-07-21")

    assert historical is not None
    assert historical["signal"] == "NO_DATA"
    assert historical["action"] == "NO_DATA"


def test_old_intraday_quote_blocks_trade_action(tmp_path: Path) -> None:
    engine = RecordingEngine(predicted_return=0.2)
    coordinator, repository = coordinator_for(tmp_path, market_frame(end="2026-07-24"), engine)
    coordinator._now = datetime.fromisoformat("2026-07-24T14:00:00+08:00")
    repository.replace_quotes(
        [
            replace(
                fresh_quote(),
                quote_time="2026-07-24T10:00:00+08:00",
                market_status="trading",
            )
        ]
    )

    item = coordinator.refresh(codes=["000001"], horizon=3, lookback=64)["items"][0]

    assert item["action"] == "NO_DATA"
    assert "STALE_QUOTE" in item["risk_flags"]


def test_signal_risk_status_blocks_trade_action(tmp_path: Path) -> None:
    engine = RecordingEngine(predicted_return=0.2)
    coordinator, repository = coordinator_for(tmp_path, market_frame(), engine)
    repository.replace_signals(
        [
            SignalSnapshot(
                code="000001",
                action="BUY",
                reason="limit move",
                history_date="2026-07-21",
                calculated_at="2026-07-21T15:00:01+08:00",
                risk_status="LIMIT_MOVE",
            )
        ]
    )

    item = coordinator.refresh(codes=["000001"], horizon=3, lookback=64)["items"][0]

    assert item["action"] == "NO_DATA"
    assert "SIGNAL_RISK_LIMIT_MOVE" in item["risk_flags"]


def test_cache_hit_rechecks_freshness_when_session_advances(tmp_path: Path) -> None:
    clock = [datetime.fromisoformat("2026-07-22T10:00:00+08:00")]
    engine = RecordingEngine()
    coordinator, _ = coordinator_for(tmp_path, market_frame(), engine)
    coordinator._now = lambda: clock[0]

    first = coordinator.refresh(codes=["000001"], horizon=3, lookback=64)
    clock[0] = datetime.fromisoformat("2026-07-23T10:00:00+08:00")
    second = coordinator.refresh(codes=["000001"], horizon=3, lookback=64)

    assert first["items"][0]["forecast"]["status"] == "ready"
    assert second["items"][0]["forecast"]["cache_hit"] is True
    assert second["items"][0]["forecast"]["status"] == "stale"
    assert second["items"][0]["action"] == "NO_DATA"
    assert len(engine.frames) == 1


def test_transient_fallback_is_not_cached_under_kronos_identity(tmp_path: Path) -> None:
    primary = FailOnceKronosEngine()
    engine = AutoForecastEngine(primary=primary)
    coordinator, _ = coordinator_for(tmp_path, market_frame(), engine)

    first = coordinator.refresh(codes=["000001"], horizon=3, lookback=64)
    second = coordinator.refresh(codes=["000001"], horizon=3, lookback=64)

    assert first["items"][0]["forecast"]["status"] == "degraded"
    assert second["items"][0]["forecast"]["status"] == "ready"
    assert second["items"][0]["forecast"]["cache_hit"] is False
    assert primary.calls == 2


def test_no_data_signal_blocks_model_trade_action(tmp_path: Path) -> None:
    engine = RecordingEngine(predicted_return=0.2)
    coordinator, repository = coordinator_for(tmp_path, market_frame(), engine)
    repository.replace_signals(
        [
            SignalSnapshot(
                code="000001",
                action="NO_DATA",
                reason="missing factors",
                history_date="2026-07-21",
                risk_status="MISSING_FACTOR",
            )
        ]
    )

    recommendation = coordinator.refresh(
        codes=["000001"], horizon=3, lookback=64
    )["items"][0]

    assert recommendation["action"] == "NO_DATA"
    assert "VALUATION_SIGNAL_UNAVAILABLE" in recommendation["risk_flags"]


def test_xshg_latest_completed_session_changes_after_close() -> None:
    timezone = ZoneInfo("Asia/Shanghai")

    assert latest_completed_trading_day(datetime(2026, 7, 24, 14, 0, tzinfo=timezone)).isoformat() == "2026-07-23"
    assert latest_completed_trading_day(datetime(2026, 7, 24, 16, 0, tzinfo=timezone)).isoformat() == "2026-07-24"


def test_dashboard_daily_roll_updates_tracked_codes_once_per_session(
    tmp_path: Path,
    monkeypatch,
) -> None:
    target = latest_completed_trading_day()
    history_dir = tmp_path / "market" / "valuation_daily"
    write_history(
        history_dir,
        market_frame(end=(target - timedelta(days=10)).isoformat()),
    )
    engine = RecordingEngine()
    app = create_app(
        database_path=tmp_path / "dashboard.sqlite3",
        provider=FakeProvider(),
        history_dir=history_dir,
        outputs_dir=tmp_path / "outputs",
        static_dir=tmp_path / "missing-static",
        auto_refresh=False,
        forecast_engine=engine,
    )
    service = app.state.dashboard_service
    seed_market_state(service.repository)
    seeded = service.forecast_coordinator.refresh(
        codes=["000001"],
        horizon=3,
        lookback=64,
    )
    assert seeded["items"][0]["forecast"]["status"] == "stale"

    calls: list[tuple[list[str], Path, str]] = []

    def fake_daily_update(symbols, *, root, end_date):
        values = list(symbols)
        calls.append((values, Path(root), pd.Timestamp(end_date).date().isoformat()))
        write_history(history_dir, market_frame(end=target.isoformat()))
        return {
            "status": "ok",
            "target_date": target.isoformat(),
            "count": len(values),
            "fresh": len(values),
            "items": [
                {
                    "symbol": "sz.000001",
                    "status": "ok",
                    "end_date": target.isoformat(),
                    "factor_through": target.isoformat(),
                }
            ],
        }

    monkeypatch.setattr(
        "quant_framework.dashboard.service.update_daily_history",
        fake_daily_update,
    )

    first = service.roll_daily_forecasts(horizon=3, lookback=64)
    second = service.roll_daily_forecasts(horizon=3, lookback=64)

    assert calls == [(["000001"], tmp_path / "market", target.isoformat())]
    assert first["status"] == "ok"
    assert first["forecast"]["items"][0]["forecast"]["data_as_of"] == target.isoformat()
    assert second["status"] == "ok"
    assert second["data_update"]["status"] == "skipped"
    assert second["forecast"]["items"][0]["forecast"]["cache_hit"] is True
    assert service.repository.get_job("daily_roll")["status"] == "ok"


def test_dashboard_daily_roll_retries_incomplete_factors_with_backoff(
    tmp_path: Path,
    monkeypatch,
) -> None:
    target = latest_completed_trading_day()
    previous = target - timedelta(days=10)
    history_dir = tmp_path / "market" / "valuation_daily"
    write_history(history_dir, market_frame(end=previous.isoformat()))
    app = create_app(
        database_path=tmp_path / "dashboard.sqlite3",
        provider=FakeProvider(),
        history_dir=history_dir,
        outputs_dir=tmp_path / "outputs",
        static_dir=tmp_path / "missing-static",
        auto_refresh=False,
        forecast_engine=RecordingEngine(),
    )
    service = app.state.dashboard_service
    seed_market_state(service.repository)
    service.forecast_coordinator.refresh(
        codes=["000001"],
        horizon=3,
        lookback=64,
    )
    original_quote = service.repository.get_quote("000001")
    calls = 0

    def incomplete_update(symbols, *, root, end_date):
        nonlocal calls
        calls += 1
        write_history(history_dir, market_frame(end=target.isoformat()))
        path = history_dir / "sz_000001.csv"
        csv_frame = pd.read_csv(path)
        csv_frame.loc[csv_frame.index[-1], ["pb", "roe"]] = pd.NA
        csv_frame.to_csv(path, index=False)
        return {
            "status": "degraded",
            "target_date": target.isoformat(),
            "count": 1,
            "fresh": 0,
            "items": [
                {
                    "symbol": "sz.000001",
                    "status": "stale",
                    "end_date": target.isoformat(),
                    "factor_through": previous.isoformat(),
                }
            ],
        }

    monkeypatch.setattr(
        "quant_framework.dashboard.service.update_daily_history",
        incomplete_update,
    )

    first = service.roll_daily_forecasts(horizon=3, lookback=64)
    second = service.roll_daily_forecasts(horizon=3, lookback=64)
    job = service.repository.get_job("daily_roll")

    assert calls == 2
    assert first["status"] == second["status"] == "degraded"
    assert first["retry_after_seconds"] == 300
    assert second["retry_after_seconds"] == 600
    assert service.repository.get_quote("000001") == original_quote
    assert job["attempts"] == 2
    assert job["next_retry_at"]


def test_daily_roll_accepts_only_complete_items_from_partial_update() -> None:
    target = "2026-07-24"
    result = {
        "items": [
            {
                "symbol": "sz.000001",
                "status": "ok",
                "end_date": target,
                "factor_through": target,
            },
            {
                "symbol": "sh.600000",
                "status": "stale",
                "end_date": target,
                "factor_through": "2026-07-23",
            },
            {
                "symbol": "sh.600036",
                "status": "error",
                "detail": "provider unavailable",
            },
            {
                "symbol": "sh.600519",
                "status": "ok",
                "end_date": "2026-07-23",
                "factor_through": target,
            },
        ]
    }

    assert DashboardService._completed_update_codes(result, target) == ["000001"]


def test_forecast_loop_survives_repeated_repository_failures(monkeypatch) -> None:
    sleeps: list[float] = []

    async def stop_after_two_retries(delay: float) -> None:
        sleeps.append(delay)
        if len(sleeps) == 3:
            raise asyncio.CancelledError

    class BrokenRepository:
        def set_job(self, *args, **kwargs) -> None:
            raise RuntimeError("database unavailable")

        def get_job(self, *args, **kwargs) -> dict:
            raise RuntimeError("database unavailable")

    class BrokenService:
        repository = BrokenRepository()
        calls = 0

        def roll_daily_forecasts(self) -> dict:
            self.calls += 1
            raise RuntimeError("database unavailable")

        @staticmethod
        def daily_roll_retry_seconds(attempts: int) -> int:
            return 300

    service = BrokenService()
    monkeypatch.setattr(
        "quant_framework.dashboard.app.asyncio.sleep",
        stop_after_two_retries,
    )

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(_forecast_loop(service))

    assert service.calls == 2
    assert sleeps == [3, 300.0, 300.0]
