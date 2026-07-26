from __future__ import annotations

import pandas as pd

from quant_framework.workflows import valuation_strategy


def test_build_cerebro_skips_one_invalid_csv(tmp_path, monkeypatch) -> None:
    (tmp_path / "bad.csv").touch()
    (tmp_path / "good.csv").touch()
    dates = pd.date_range("2022-01-01", periods=510, freq="D")
    valid = pd.DataFrame(
        {
            "open": [10.0] * len(dates),
            "high": [10.5] * len(dates),
            "low": [9.5] * len(dates),
            "close": [10.0] * len(dates),
            "volume": [1000.0] * len(dates),
            "openinterest": [0.0] * len(dates),
            "pe_ttm": [12.0] * len(dates),
            "pb": [1.2] * len(dates),
            "roe": [15.0] * len(dates),
        },
        index=dates,
    )

    def fake_load(path):
        if path.name == "bad.csv":
            raise ValueError("missing roe")
        return valid

    monkeypatch.setattr(valuation_strategy, "load_valuation_csv", fake_load)

    cerebro = valuation_strategy.build_cerebro(
        data_dir=tmp_path,
        cash=100_000,
        period=500,
        max_files=10,
        print_data_load=False,
    )

    assert [data._name for data in cerebro.datas] == ["good"]


def test_build_cerebro_reads_repository_and_filters_suspended_rows(tmp_path, monkeypatch) -> None:
    dates = pd.date_range("2022-01-01", periods=512, freq="D")
    frame = pd.DataFrame(
        {
            "date": dates,
            "symbol": ["sz.000001"] * len(dates),
            "open": [10.0] * len(dates),
            "high": [10.5] * len(dates),
            "low": [9.5] * len(dates),
            "close": [10.0] * len(dates),
            "volume": [1000.0] * len(dates),
            "amount": [10_000.0] * len(dates),
            "trade_status": [0] + [1] * (len(dates) - 1),
            "pe_ttm": [12.0] * len(dates),
            "pb": [1.2] * len(dates),
            "roe": [15.0] * len(dates),
            "roe_pub_date": pd.to_datetime(["2021-10-30"] * len(dates)),
            "roe_stat_date": pd.to_datetime(["2021-09-30"] * len(dates)),
        }
    )

    class FakeRepository:
        def __init__(self, root) -> None:
            assert root == tmp_path

        def list_symbols(self, limit=None):
            assert limit == 10
            return ["sz.000001"]

        def load_daily(self, symbol, start_date=None, end_date=None):
            assert symbol == "sz.000001"
            return frame

    monkeypatch.setattr(valuation_strategy, "MarketDataRepository", FakeRepository)

    cerebro = valuation_strategy.build_cerebro(
        data_dir=tmp_path,
        cash=100_000,
        period=500,
        max_files=10,
        print_data_load=False,
    )

    assert [data._name for data in cerebro.datas] == ["sz.000001"]
    assert len(cerebro.datas[0]) == 0
    assert cerebro.datas[0].p.dataname.index.min() == pd.Timestamp("2022-01-02")
    assert "openinterest" in cerebro.datas[0].p.dataname.columns
