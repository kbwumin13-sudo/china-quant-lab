"""Market data providers."""

from __future__ import annotations

from abc import ABC, abstractmethod
import re

import pandas as pd
import requests


STANDARD_COLUMNS = ["date", "open", "high", "low", "close", "volume", "amount", "symbol"]


class DataProvider(ABC):
    """Abstract market data provider interface."""

    @abstractmethod
    def fetch_daily(self, symbol: str, start_date: str, end_date: str) -> pd.DataFrame:
        """Fetch daily OHLCV data using YYYYMMDD or YYYY-MM-DD dates."""


class AkshareDataProvider(DataProvider):
    """A-share daily data provider backed by akshare."""

    def __init__(self, *, adjust: str = "qfq") -> None:
        if adjust not in {"", "qfq", "hfq"}:
            raise ValueError("adjust must be '', 'qfq', or 'hfq'")
        self.adjust = adjust

    def fetch_daily(self, symbol: str, start_date: str, end_date: str) -> pd.DataFrame:
        import akshare as ak

        start = _compact_date(start_date)
        end = _compact_date(end_date)
        prefixed = _exchange_symbol(symbol)
        try:
            raw = ak.stock_zh_a_daily(
                symbol=prefixed,
                start_date=start,
                end_date=end,
                adjust=self.adjust,
            )
            if raw.empty:
                raise ValueError("Sina returned an empty daily frame")
        except Exception as primary_error:  # noqa: BLE001 - Eastmoney is the provider-level fallback.
            try:
                raw = ak.stock_zh_a_hist(
                    symbol=symbol,
                    period="daily",
                    start_date=start,
                    end_date=end,
                    adjust=self.adjust,
                )
            except Exception as fallback_error:  # noqa: BLE001 - preserve both upstream failures.
                raise RuntimeError(
                    f"Both AkShare daily sources failed for {symbol}: "
                    f"Sina={type(primary_error).__name__}; "
                    f"Eastmoney={type(fallback_error).__name__}"
                ) from fallback_error
        if raw.empty:
            raise ValueError(f"No daily data returned for {symbol} from {start_date} to {end_date}.")
        return normalize_daily(raw, symbol)


class SinaDailyCloseProvider(DataProvider):
    """Fetch the completed current-session bar from Sina's quote endpoint."""

    def fetch_daily(self, symbol: str, start_date: str, end_date: str) -> pd.DataFrame:
        provider_symbol = _exchange_symbol(symbol)
        response = requests.get(
            f"https://hq.sinajs.cn/list={provider_symbol}",
            headers={"Referer": "https://finance.sina.com.cn/", "User-Agent": "Mozilla/5.0"},
            timeout=10,
        )
        response.encoding = "gbk"
        response.raise_for_status()
        match = re.search(r'="(?P<body>.*?)";', response.text)
        if match is None:
            raise ValueError(f"Sina returned no quote for {symbol}")
        fields = match.group("body").split(",")
        if len(fields) < 32 or not fields[0]:
            raise ValueError(f"Sina returned an invalid quote for {symbol}")
        quote_date = pd.Timestamp(fields[30])
        if not pd.Timestamp(start_date) <= quote_date <= pd.Timestamp(end_date):
            raise ValueError(
                f"Sina quote date {quote_date.date()} is outside {start_date}..{end_date}"
            )
        raw = pd.DataFrame(
            [
                {
                    "date": quote_date,
                    "open": fields[1],
                    "high": fields[4],
                    "low": fields[5],
                    "close": fields[3],
                    "volume": fields[8],
                    "amount": fields[9],
                }
            ]
        )
        return normalize_daily(raw, symbol)


def normalize_daily(df: pd.DataFrame, symbol: str) -> pd.DataFrame:
    """Convert akshare-style Chinese columns to the framework schema."""

    rename_map = {
        "日期": "date",
        "开盘": "open",
        "最高": "high",
        "最低": "low",
        "收盘": "close",
        "成交量": "volume",
        "成交额": "amount",
    }
    normalized = df.rename(columns=rename_map).copy()
    missing = [column for column in STANDARD_COLUMNS[:-1] if column not in normalized.columns]
    if missing:
        raise ValueError(f"Daily data is missing required columns: {missing}")

    normalized["date"] = pd.to_datetime(normalized["date"])
    normalized["symbol"] = symbol
    normalized = normalized[STANDARD_COLUMNS].sort_values("date").reset_index(drop=True)

    numeric_columns = ["open", "high", "low", "close", "volume", "amount"]
    normalized[numeric_columns] = normalized[numeric_columns].apply(pd.to_numeric, errors="coerce")
    normalized = normalized.dropna(subset=["open", "high", "low", "close"])
    if normalized.empty:
        raise ValueError(f"Daily data for {symbol} is empty after normalization.")
    return normalized


def _compact_date(value: str) -> str:
    return value.replace("-", "")


def _exchange_symbol(value: str) -> str:
    digits = "".join(character for character in str(value) if character.isdigit())[-6:].zfill(6)
    prefix = "sh" if digits.startswith(("6", "9")) else "sz"
    return f"{prefix}{digits}"
