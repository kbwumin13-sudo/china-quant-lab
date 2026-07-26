from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

import pandas as pd

from quant_framework.dashboard.provider import FallbackMarketProvider, SinaBaoStockMarketProvider, _market_status, parse_sina_quotes
from quant_framework.domain import MarketStatus


def test_parse_sina_quote_includes_market_fields() -> None:
    fields = [""] * 32
    fields[0] = "浦发银行"
    fields[1] = "9.00"
    fields[2] = "9.10"
    fields[3] = "9.20"
    fields[4] = "9.30"
    fields[5] = "8.90"
    fields[8] = "1000"
    fields[9] = "9200"
    fields[30] = "2026-07-13"
    fields[31] = "10:30:00"
    text = f'var hq_str_sh600000="{",".join(fields)}";'

    quote = parse_sina_quotes(
        text,
        names={"sh600000": "浦发银行"},
        market_now=datetime(2026, 7, 13, 10, 30, tzinfo=ZoneInfo("Asia/Shanghai")),
    )[0]

    assert quote.code == "600000"
    assert quote.price == 9.2
    assert quote.previous_close == 9.1
    assert round(quote.change_pct or 0, 4) == 1.0989
    assert quote.volume == 1000
    assert quote.amount == 9200
    assert quote.source == "sina-baostock"
    assert quote.market_status == "trading"


def test_fallback_provider_uses_second_source_after_failure() -> None:
    class Broken:
        def fetch_quotes(self):
            raise ConnectionError("primary unavailable")

    class Working:
        def fetch_quotes(self):
            return ["snapshot"]

    assert FallbackMarketProvider(Broken(), Working()).fetch_quotes() == ["snapshot"]


def test_market_is_closed_after_closing_auction_timestamp() -> None:
    timestamp = datetime(2026, 7, 13, 15, 0, 3, tzinfo=ZoneInfo("Asia/Shanghai"))

    assert _market_status(timestamp, has_price=True) is MarketStatus.CLOSED


def test_sina_provider_uses_local_security_master_without_baostock(tmp_path) -> None:
    master = tmp_path / "security_master.parquet"
    pd.DataFrame(
        {
            "symbol": ["sh.600000", "sz.000001", "sh.600001"],
            "name": ["浦发银行", "平安银行", "退市股"],
            "status": ["1", "1", "0"],
        }
    ).to_parquet(master, index=False)

    provider = SinaBaoStockMarketProvider(master)

    assert provider._stock_universe() == [
        ("sh600000", "浦发银行"),
        ("sz000001", "平安银行"),
    ]
