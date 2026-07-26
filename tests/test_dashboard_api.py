from __future__ import annotations

import csv
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path

import pandas as pd
from fastapi.testclient import TestClient

from quant_framework.dashboard import QuoteSnapshot, create_app
from quant_framework.dashboard import history as history_module
from quant_framework.dashboard.history import latest_required_history_day
from quant_framework.data.acquisition import AcquisitionCheckpoint, AcquisitionConfig


class FakeProvider:
    def __init__(self, quotes: list[QuoteSnapshot] | None = None, error: Exception | None = None) -> None:
        self.quotes = quotes or []
        self.error = error

    def fetch_quotes(self) -> list[QuoteSnapshot]:
        if self.error:
            raise self.error
        return self.quotes


def quote(code: str, name: str, price: float, change_pct: float, *, stale: bool = False) -> QuoteSnapshot:
    previous = price / (1 + change_pct / 100)
    return QuoteSnapshot(
        code=code,
        name=name,
        price=price,
        previous_close=previous,
        change=price - previous,
        change_pct=change_pct,
        open=previous,
        high=max(price, previous),
        low=min(price, previous),
        volume=1_000,
        amount=10_000,
        industry="银行" if code.startswith("0") else "制造",
        source="fake",
        quote_time=datetime.now().astimezone().isoformat(timespec="seconds"),
        received_at=datetime.now().astimezone().isoformat(timespec="seconds"),
        market_status="trading",
        is_stale=stale,
    )


def write_history(root: Path, code: str, *, count: int = 500, latest_pb: float = 2.0, roe: float = 12.0) -> None:
    root.mkdir(parents=True, exist_ok=True)
    prefix = "sh" if code.startswith("6") else "sz"
    path = root / f"{prefix}_{code}.csv"
    start = datetime.now().date() - timedelta(days=count - 1)
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(
            handle,
            fieldnames=["date", "symbol", "open", "high", "low", "close", "volume", "pb", "roe"],
        )
        writer.writeheader()
        for index in range(count):
            pb = 3.0 + (index % 20) / 100
            if index == count - 1:
                pb = latest_pb
            close = pb * 10
            writer.writerow(
                {
                    "date": (start + timedelta(days=index)).isoformat(),
                    "symbol": f"{prefix}.{code}",
                    "open": close,
                    "high": close,
                    "low": close,
                    "close": close,
                    "volume": 1000,
                    "pb": pb,
                    "roe": roe,
                }
            )


def test_valuation_history_reads_unified_parquet_through_repository(tmp_path: Path, monkeypatch) -> None:
    dates = pd.to_datetime(["2024-01-02", "2024-01-03"])
    frame = pd.DataFrame(
        {
            "date": dates,
            "symbol": ["sz.000001", "sz.000001"],
            "open": [9.8, 10.0],
            "high": [10.1, 10.5],
            "low": [9.7, 9.9],
            "close": [10.0, 10.4],
            "volume": [1000, 1200],
            "amount": [10_000, 12_480],
            "trade_status": [1, 1],
            "pe_ttm": [10.0, 10.4],
            "pb": [1.0, 1.04],
            "roe": [12.0, 12.0],
            "roe_pub_date": pd.to_datetime(["2023-10-30", "2023-10-30"]),
            "roe_stat_date": pd.to_datetime(["2023-09-30", "2023-09-30"]),
        }
    )

    class FakeRepository:
        def __init__(self, root: Path) -> None:
            assert root == tmp_path

        def list_symbols(self, limit=None):
            assert limit is None
            return ["sz.000001"]

        def load_security_master(self):
            return pd.DataFrame({"symbol": ["sz.000001"], "name": ["平安银行"]})

        def load_daily(self, symbol, start_date=None, end_date=None):
            assert symbol in {"sz.000001", "000001"}
            return frame

    monkeypatch.setattr(history_module, "MarketDataRepository", FakeRepository)
    history = history_module.ValuationHistory(tmp_path / "valuation_daily")

    assert history.series_for("000001") == {
        "dates": ["2024-01-02", "2024-01-03"],
        "close": [10.0, 10.4],
        "pb": [1.0, 1.04],
        "roe": [12.0, 12.0],
    }
    quote = history.local_quotes()[0]
    assert quote.code == "000001"
    assert quote.name == "平安银行"
    assert quote.price == 10.4
    assert quote.previous_close == 10.0
    assert quote.amount == 12_480


def test_live_signal_requires_history_through_prior_business_day() -> None:
    monday = datetime(2026, 7, 13, 10, 0)
    tuesday_after_close = datetime(2026, 7, 14, 16, 0)

    assert latest_required_history_day(monday).isoformat() == "2026-07-10"
    assert latest_required_history_day(tuesday_after_close).isoformat() == "2026-07-13"


def client_for(tmp_path: Path, provider: FakeProvider, *, with_history: bool = False) -> TestClient:
    history = tmp_path / "history"
    if with_history:
        write_history(history, "000001")
        write_history(history, "600000")
    app = create_app(
        database_path=tmp_path / "dashboard.sqlite3",
        provider=provider,
        history_dir=history,
        outputs_dir=tmp_path / "outputs",
        static_dir=tmp_path / "missing-static",
        auto_refresh=False,
    )
    return TestClient(app)


def test_market_refresh_pagination_search_sort_and_filters(tmp_path: Path) -> None:
    provider = FakeProvider(
        [quote("000001", "平安银行", 10, 2.0), quote("600000", "浦发银行", 8, -1.0)]
    )
    with client_for(tmp_path, provider, with_history=True) as client:
        refreshed = client.post("/api/system/refresh")
        assert refreshed.status_code == 200
        assert refreshed.json()["status"] == "ok"

        response = client.get("/api/market", params={"page_size": 1, "sort_by": "change_pct", "sort_order": "desc"})
        body = response.json()
        assert body["total"] == 2
        assert body["items"][0]["code"] == "000001"
        assert body["summary"] == {"total": 2, "up": 1, "down": 1, "flat": 0}
        assert 0 <= body["coverage"] <= 1

        searched = client.get("/api/market", params={"search": "浦发", "direction": "down"}).json()
        assert [item["code"] for item in searched["items"]] == ["600000"]


def test_portfolio_crud_requires_board_lot_and_signal_refresh_does_not_mutate_it(tmp_path: Path) -> None:
    provider = FakeProvider([quote("000001", "平安银行", 10, 1.0)])
    with client_for(tmp_path, provider, with_history=True) as client:
        client.post("/api/system/refresh")
        invalid = client.post(
            "/api/portfolio",
            json={"code": "000001", "name": "平安银行", "quantity": 50, "cost": 9.5, "buy_date": "2026-07-01"},
        )
        assert invalid.status_code == 422

        created = client.post(
            "/api/portfolio",
            json={"code": "000001", "name": "平安银行", "quantity": 100, "cost": 9.5, "buy_date": "2026-07-01"},
        )
        assert created.status_code == 201
        position_id = created.json()["id"]
        assert created.json()["pnl"] == 50.0

        client.post("/api/system/refresh")
        assert client.get("/api/portfolio").json()["total"] == 1

        updated = client.patch(f"/api/portfolio/{position_id}", json={"quantity": 200})
        assert updated.json()["quantity"] == 200
        assert client.delete(f"/api/portfolio/{position_id}").status_code == 204
        assert client.get("/api/portfolio").json()["total"] == 0


def test_refresh_executes_and_exposes_paper_portfolio(tmp_path: Path) -> None:
    provider = FakeProvider([quote("000001", "平安银行", 10, 1.0)])
    with client_for(tmp_path, provider, with_history=True) as client:
        refreshed = client.post("/api/system/refresh").json()
        paper = client.get("/api/paper").json()
        paused = client.patch("/api/paper/config", json={"enabled": False}).json()

    assert refreshed["paper_fills"] == 1
    assert paper["account"]["enabled"] is True
    assert paper["account"]["equity"] > 0
    assert paper["positions"][0]["code"] == "000001"
    assert paper["positions"][0]["quantity"] % 100 == 0
    assert paper["orders"][0]["side"] == "BUY"
    assert paused["account"]["enabled"] is False


def test_refresh_failure_keeps_cached_quotes_and_reports_backoff(tmp_path: Path) -> None:
    provider = FakeProvider([quote("000001", "平安银行", 10, 1.0)])
    with client_for(tmp_path, provider) as client:
        assert client.post("/api/system/refresh").json()["status"] == "ok"
        provider.error = ConnectionError("provider unavailable")
        failed = client.post("/api/system/refresh").json()
        assert failed["status"] == "error"
        assert failed["using_cached_data"] is True
        assert failed["next_retry_at"]
        assert client.get("/api/market").json()["items"][0]["price"] == 10
        status = client.get("/api/system/status").json()
        assert status["jobs"][0]["status"] == "error"


def test_quote_older_than_45_seconds_is_stale_and_disables_signal(tmp_path: Path) -> None:
    old_quote = replace(
        quote("000001", "平安银行", 10, 1.0),
        quote_time=(datetime.now().astimezone() - timedelta(seconds=60)).isoformat(),
    )
    with client_for(tmp_path, FakeProvider([old_quote]), with_history=True) as client:
        assert client.post("/api/system/refresh").json()["status"] == "ok"
        item = client.get("/api/market").json()["items"][0]
        signal = client.get("/api/signals").json()["items"][0]

    assert item["is_stale"] is True
    assert item["signal"] == "NO_DATA"
    assert signal["action"] == "NO_DATA"
    assert signal["risk_status"] == "STALE_QUOTE"


def test_local_csv_fallback_is_stale_and_never_emits_trade_signal(tmp_path: Path) -> None:
    history = tmp_path / "history"
    write_history(history, "000001")
    app = create_app(
        database_path=tmp_path / "dashboard.sqlite3",
        provider=FakeProvider(error=ConnectionError("offline")),
        history_dir=history,
        static_dir=tmp_path / "missing-static",
        auto_refresh=False,
    )
    with TestClient(app) as client:
        market = client.get("/api/market").json()
        assert market["total"] == 1
        assert market["items"][0]["source"] == "local-cache"
        assert market["items"][0]["is_stale"] is True
        assert market["items"][0]["signal"] == "NO_DATA"
        assert client.post("/api/system/refresh").json()["status"] == "error"


def test_detail_signals_backtests_and_static_directory_are_optional(tmp_path: Path) -> None:
    provider = FakeProvider([quote("000001", "平安银行", 10, 1.0, stale=True)])
    with client_for(tmp_path, provider, with_history=True) as client:
        client.post("/api/system/refresh")
        detail = client.get("/api/stocks/000001")
        assert detail.status_code == 200
        assert len(detail.json()["history"]["dates"]) == 500
        assert client.get("/api/stocks/999999").status_code == 404
        signals = client.get("/api/signals", params={"action": "NO_DATA"}).json()
        assert signals["total"] >= 1
        backtests = client.get("/api/backtests").json()
        assert backtests["strategy"]["pb_period"] == 500
        assert client.get("/").status_code == 404


def test_backtests_include_equity_trades_and_statistics(tmp_path: Path) -> None:
    outputs = tmp_path / "outputs"
    outputs.mkdir()
    (outputs / "000001_metrics.csv").write_text(
        ",value\ntotal_return,0.12\ntrade_count,1\n", encoding="utf-8"
    )
    (outputs / "000001_equity.csv").write_text(
        "date,equity\n2024-01-02,100000\n2024-01-03,101000\n", encoding="utf-8"
    )
    (outputs / "000001_trades.csv").write_text(
        "ref,return_pct\n1,0.03\n", encoding="utf-8"
    )
    (outputs / "000001_stats_validation.csv").write_text(
        ",value\nt_p_value,0.2\n", encoding="utf-8"
    )
    app = create_app(
        database_path=tmp_path / "dashboard.sqlite3",
        provider=FakeProvider(),
        history_dir=tmp_path / "history",
        outputs_dir=outputs,
        static_dir=tmp_path / "missing-static",
        auto_refresh=False,
    )

    with TestClient(app) as client:
        run = client.get("/api/backtests").json()["runs"][0]

    assert run["equity"][1] == {"date": "2024-01-03", "equity": "101000"}
    assert run["trades"][0]["return_pct"] == "0.03"
    assert run["statistics"]["t_p_value"] == 0.2
    assert run["id"] == "000001_metrics"
    assert run["updated_at"]


def test_system_status_syncs_new_history_files_into_market_cache(tmp_path: Path) -> None:
    history = tmp_path / "history"
    write_history(history, "000001")
    app = create_app(
        database_path=tmp_path / "dashboard.sqlite3",
        provider=FakeProvider(),
        history_dir=history,
        static_dir=tmp_path / "missing-static",
        auto_refresh=False,
    )

    with TestClient(app) as client:
        assert client.get("/api/market").json()["total"] == 1
        write_history(history, "600000")
        status = client.get("/api/system/status").json()
        market = client.get("/api/market").json()

    assert status["jobs"][0]["name"] == "history_sync"
    assert market["total"] == 2
    assert {item["code"] for item in market["items"]} == {"000001", "600000"}


def test_system_status_includes_acquisition_progress(tmp_path: Path) -> None:
    market_root = tmp_path / "market"
    config = AcquisitionConfig(
        start_date="2020-01-01",
        end_date="2020-12-31",
        data_dir=market_root,
        output_dir=tmp_path / "reports",
    )
    checkpoint = AcquisitionCheckpoint(market_root / "acquisition.sqlite3")
    run_id = checkpoint.begin(config, "2020-12-31", ["sh.600000", "sz.000001"])
    checkpoint.mark_symbol(run_id, "sh.600000", "success")
    checkpoint.mark_symbol(run_id, "sz.000001", "running")
    checkpoint.close()

    app = create_app(
        database_path=tmp_path / "dashboard.sqlite3",
        provider=FakeProvider(),
        history_dir=market_root / "valuation_daily",
        static_dir=tmp_path / "missing-static",
        auto_refresh=False,
    )
    with TestClient(app) as client:
        acquisition = client.get("/api/system/status").json()["acquisition"]

    assert acquisition["status"] == "running"
    assert acquisition["completed"] == 1
    assert acquisition["total"] == 2
    assert acquisition["progress_pct"] == 50.0
    assert acquisition["running"] == 1
