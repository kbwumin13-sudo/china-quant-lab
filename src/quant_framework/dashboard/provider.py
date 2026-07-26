"""Full-market quote providers."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, time as wall_time, timedelta
import re
from pathlib import Path
from typing import Protocol
from zoneinfo import ZoneInfo

import baostock as bs
import pandas as pd
import requests

from quant_framework.domain import MarketStatus, QuoteSnapshot as DomainQuoteSnapshot

from .adapters import quote_from_domain
from .models import QuoteSnapshot


class MarketProvider(Protocol):
    def fetch_quotes(self) -> list[QuoteSnapshot]: ...


class AkShareMarketProvider:
    """Fetch a single full A-share snapshot through AkShare."""

    def fetch_quotes(self) -> list[QuoteSnapshot]:
        import akshare as ak

        raw = ak.stock_zh_a_spot_em()
        if raw is None or raw.empty:
            raise RuntimeError("AkShare returned an empty A-share snapshot.")
        received_at = datetime.now().astimezone()
        quote_time = datetime.now(ZoneInfo("Asia/Shanghai"))
        quotes = [self._normalize(row, received_at, quote_time) for _, row in raw.iterrows()]
        return [quote for quote in quotes if quote.code]

    @staticmethod
    def _normalize(row: pd.Series, received_at: datetime, quote_time: datetime) -> QuoteSnapshot:
        code = str(row.get("代码", "")).strip().zfill(6)
        price = _number(row.get("最新价"))
        change = _number(row.get("涨跌额"))
        previous_close = price - change if price is not None and change is not None else None
        domain_quote = DomainQuoteSnapshot(
            symbol=code,
            name=str(row.get("名称", code)),
            price=price,
            previous_close=previous_close,
            change=change,
            change_pct=_number(row.get("涨跌幅")),
            open=_number(row.get("今开")),
            high=_number(row.get("最高")),
            low=_number(row.get("最低")),
            volume=_number(row.get("成交量")),
            amount=_number(row.get("成交额")),
            source="akshare-eastmoney",
            quote_time=quote_time,
            received_at=received_at,
            market_status=_market_status(quote_time, has_price=bool(price and price > 0)),
            stale=False,
            suspended=not bool(price and price > 0),
        )
        return quote_from_domain(domain_quote, industry=_text(row.get("所属行业")))


class FallbackMarketProvider:
    """Try providers in order and return the first non-empty full-market snapshot."""

    def __init__(self, *providers: MarketProvider) -> None:
        self.providers = providers

    def fetch_quotes(self) -> list[QuoteSnapshot]:
        errors = []
        for provider in self.providers:
            try:
                quotes = provider.fetch_quotes()
                if quotes:
                    return quotes
                errors.append(f"{type(provider).__name__}: empty snapshot")
            except Exception as exc:  # noqa: BLE001 - fallback is the purpose of this boundary.
                errors.append(f"{type(provider).__name__}: {type(exc).__name__}: {exc}")
        raise RuntimeError("; ".join(errors) or "No market provider configured")


class SinaBaoStockMarketProvider:
    """Use Baostock for the A-share universe and Sina for batched quotes."""

    batch_size = 180
    max_workers = 6

    def __init__(
        self,
        security_master_path: str | Path = "data/market/security_master.parquet",
    ) -> None:
        self._universe_date: date | None = None
        self._universe: list[tuple[str, str]] = []
        self.security_master_path = Path(security_master_path)

    def fetch_quotes(self) -> list[QuoteSnapshot]:
        universe = self._stock_universe()
        names = {code: name for code, name in universe}
        codes = [code for code, _ in universe]
        batches = [codes[index : index + self.batch_size] for index in range(0, len(codes), self.batch_size)]
        quotes: list[QuoteSnapshot] = []
        errors = []
        with ThreadPoolExecutor(max_workers=self.max_workers) as executor:
            futures = [executor.submit(self._fetch_batch, batch, names) for batch in batches]
            for future in as_completed(futures):
                try:
                    quotes.extend(future.result())
                except Exception as exc:  # noqa: BLE001 - one failed batch must not discard the market.
                    errors.append(f"{type(exc).__name__}: {exc}")
        if not quotes:
            raise RuntimeError("Sina returned no quotes: " + "; ".join(errors[:3]))
        return list({quote.code: quote for quote in quotes}.values())

    def _stock_universe(self) -> list[tuple[str, str]]:
        today = datetime.now(ZoneInfo("Asia/Shanghai")).date()
        if self._universe_date == today and self._universe:
            return self._universe
        local = self._local_stock_universe()
        if local:
            self._universe = local
            self._universe_date = today
            return self._universe
        login = bs.login()
        if login.error_code != "0":
            raise RuntimeError(f"Baostock login failed: {login.error_code} {login.error_msg}")
        try:
            rows = []
            fields = None
            for offset in range(11):
                day = (today - timedelta(days=offset)).isoformat()
                result = bs.query_all_stock(day=day)
                if result.error_code != "0":
                    continue
                fields = result.fields
                rows = []
                while result.next():
                    rows.append(result.get_row_data())
                if rows:
                    break
        finally:
            bs.logout()
        if not rows or fields is None:
            raise RuntimeError("Baostock returned no A-share universe")
        frame = pd.DataFrame(rows, columns=fields)
        frame = frame[frame["code"].str.match(r"^(sh|sz)\.\d{6}$", na=False)].copy()
        frame = frame[
            frame["code"].str.contains(
                r"^(?:sh\.(?:600|601|603|605|688)|sz\.(?:000|001|002|003|300|301))",
                regex=True,
            )
        ].copy()
        frame = frame[~frame["code_name"].astype(str).str.contains("指数|转债|基金|ETF|B股", regex=True)]
        self._universe = [
            (str(row.code).replace(".", ""), str(row.code_name or row.code))
            for row in frame.itertuples(index=False)
        ]
        self._universe_date = today
        return self._universe

    def _local_stock_universe(self) -> list[tuple[str, str]]:
        if not self.security_master_path.is_file():
            return []
        frame = pd.read_parquet(self.security_master_path)
        required = {"symbol", "name"}
        if not required.issubset(frame.columns):
            return []
        if "status" in frame.columns:
            frame = frame[frame["status"].astype(str).eq("1")]
        frame = frame[
            frame["symbol"].astype(str).str.match(
                r"^(?:sh\.(?:600|601|603|605|688)|sz\.(?:000|001|002|003|300|301))",
                na=False,
            )
        ]
        return [
            (str(row.symbol).replace(".", ""), str(row.name or row.symbol))
            for row in frame.itertuples(index=False)
        ]

    @staticmethod
    def _fetch_batch(codes: list[str], names: dict[str, str]) -> list[QuoteSnapshot]:
        response = requests.get(
            "https://hq.sinajs.cn/list=" + ",".join(codes),
            headers={"Referer": "https://finance.sina.com.cn/", "User-Agent": "Mozilla/5.0"},
            timeout=10,
        )
        response.encoding = "gbk"
        response.raise_for_status()
        return parse_sina_quotes(response.text, names=names)


def parse_sina_quotes(
    text: str,
    *,
    names: dict[str, str] | None = None,
    market_now: datetime | None = None,
) -> list[QuoteSnapshot]:
    """Parse Sina's quote wire format into the dashboard contract."""

    received_at = datetime.now().astimezone()
    market_now = market_now or datetime.now(ZoneInfo("Asia/Shanghai"))
    names = names or {}
    quotes = []
    pattern = re.compile(r'var hq_str_(?P<code>\w+)="(?P<body>.*?)";')
    for match in pattern.finditer(text):
        fields = match.group("body").split(",")
        if len(fields) < 32 or not fields[0]:
            continue
        provider_code = match.group("code")
        code = provider_code[2:]
        price = _number(fields[3])
        previous_close = _number(fields[2])
        change = price - previous_close if price is not None and previous_close is not None else None
        change_pct = change / previous_close * 100 if change is not None and previous_close else None
        try:
            quote_time = datetime.fromisoformat(f"{fields[30]}T{fields[31]}").replace(
                tzinfo=ZoneInfo("Asia/Shanghai")
            )
        except ValueError:
            quote_time = datetime.now(ZoneInfo("Asia/Shanghai"))
        domain_quote = DomainQuoteSnapshot(
            symbol=code,
            name=names.get(provider_code, fields[0]),
            price=price,
            previous_close=previous_close,
            change=change,
            change_pct=change_pct,
            open=_number(fields[1]),
            high=_number(fields[4]),
            low=_number(fields[5]),
            volume=_number(fields[8]),
            amount=_number(fields[9]),
            source="sina-baostock",
            quote_time=quote_time,
            received_at=received_at,
            market_status=_market_status(market_now, has_price=bool(price and price > 0)),
            stale=False,
            suspended=not bool(price and price > 0),
        )
        quotes.append(quote_from_domain(domain_quote))
    return quotes


def _number(value: object) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if pd.notna(number) else None


def _text(value: object) -> str | None:
    if value is None or pd.isna(value):
        return None
    text = str(value).strip()
    return text or None


def _market_status(now: datetime, *, has_price: bool) -> MarketStatus:
    if not has_price:
        return MarketStatus.SUSPENDED
    if now.weekday() >= 5:
        return MarketStatus.CLOSED
    clock = now.time().replace(tzinfo=None)
    if wall_time(9, 30) <= clock <= wall_time(11, 30) or wall_time(13) <= clock <= wall_time(15):
        return MarketStatus.OPEN
    if clock < wall_time(9, 30):
        return MarketStatus.PRE_OPEN
    return MarketStatus.CLOSED
