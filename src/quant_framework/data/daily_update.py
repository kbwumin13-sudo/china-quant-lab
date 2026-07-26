"""Targeted daily OHLCVA refresh with factor-preserving atomic replacement."""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Iterable

import pandas as pd

from .acquisition import DAILY_COLUMNS, MarketParquetStore, validate_daily
from .market_repository import MarketDataRepository
from .provider import AkshareDataProvider, DataProvider
from quant_framework.trading_calendar import latest_completed_trading_day


FACTOR_COLUMNS = ("trade_status", "pe_ttm", "pb", "roe", "roe_pub_date", "roe_stat_date")


def update_daily_history(
    symbols: Iterable[str],
    *,
    root: str | Path = "data/market",
    provider: DataProvider | None = None,
    raw_price_provider: DataProvider | None = None,
    start_date: str = "2015-01-01",
    end_date: str | date | None = None,
) -> dict:
    """Refresh selected OHLCVA histories while retaining only dated factor observations."""

    data_root = Path(root)
    source = provider or AkshareDataProvider(adjust="qfq")
    raw_source = raw_price_provider or (
        AkshareDataProvider(adjust="") if provider is None else None
    )
    repository = MarketDataRepository(data_root, refresh_catalog=False)
    store = MarketParquetStore(data_root)
    target = pd.Timestamp(end_date or latest_completed_trading_day()).date().isoformat()
    items: list[dict] = []

    for value in dict.fromkeys(symbols):
        symbol = _market_symbol(value)
        try:
            try:
                existing = repository.load_daily(symbol)
            except FileNotFoundError:
                existing = pd.DataFrame()
            fresh = source.fetch_daily(_code(symbol), start_date, target)
            raw_prices = (
                raw_source.fetch_daily(_code(symbol), start_date, target)
                if raw_source is not None
                else pd.DataFrame()
            )
            merged = _merge_daily(fresh, existing, symbol, raw_prices=raw_prices)
            metrics = validate_daily(merged, symbol=symbol)
            store.replace_daily(symbol, merged)
            factor_rows = merged.dropna(subset=["pb", "roe"])
            factor_through = (
                pd.Timestamp(factor_rows["date"].max()).date().isoformat()
                if not factor_rows.empty
                else None
            )
            price_fresh = pd.Timestamp(metrics["end_date"]).date() >= pd.Timestamp(target).date()
            factors_fresh = factor_through == target
            is_fresh = price_fresh and factors_fresh
            items.append(
                {
                    "symbol": symbol,
                    "status": "ok" if is_fresh else "stale",
                    "adjustment": "qfq-full-replacement",
                    "factor_method": "point-in-time-carry-forward",
                    "factor_through": factor_through,
                    **metrics,
                    **(
                        {}
                        if is_fresh
                        else {
                            "detail": (
                                f"History/factors end at {metrics['end_date']}/{factor_through}; "
                                f"required {target}"
                            )
                        }
                    ),
                }
            )
        except Exception as exc:  # noqa: BLE001 - one symbol must not abort a daily roll.
            items.append(
                {
                    "symbol": symbol,
                    "status": "error",
                    "detail": f"{type(exc).__name__}: {exc}",
                }
            )

    succeeded = sum(item["status"] in {"ok", "stale"} for item in items)
    fresh = sum(item["status"] == "ok" for item in items)
    if succeeded:
        repository.refresh_catalog()
    return {
        "status": "ok" if fresh == len(items) and items else "degraded",
        "provider": "sina+akshare",
        "target_date": target,
        "count": len(items),
        "succeeded": succeeded,
        "fresh": fresh,
        "items": items,
    }


def _merge_daily(
    fresh: pd.DataFrame,
    existing: pd.DataFrame,
    symbol: str,
    *,
    raw_prices: pd.DataFrame | None = None,
) -> pd.DataFrame:
    market_columns = ("date", "open", "high", "low", "close", "volume", "amount", "symbol")
    frames: list[pd.DataFrame] = []
    if not existing.empty:
        frames.append(existing.loc[:, [column for column in market_columns if column in existing]].copy())
    if not fresh.empty:
        frames.append(fresh.loc[:, [column for column in market_columns if column in fresh]].copy())
    if not frames:
        raise ValueError(f"No daily history is available for {symbol}")
    frame = pd.concat(frames, ignore_index=True)
    frame["date"] = pd.to_datetime(frame["date"], errors="coerce").dt.normalize()
    frame["symbol"] = symbol
    frame = frame.sort_values("date", kind="stable").drop_duplicates("date", keep="last")
    factor_frame = pd.DataFrame(columns=("date", *FACTOR_COLUMNS))
    if not existing.empty:
        retained = [column for column in ("date", *FACTOR_COLUMNS) if column in existing]
        factor_frame = existing[retained].copy()
        factor_frame["date"] = pd.to_datetime(factor_frame["date"], errors="coerce").dt.normalize()
        factor_frame = factor_frame.sort_values("date").drop_duplicates("date", keep="last")
    frame = frame.merge(factor_frame, on="date", how="left")
    if raw_prices is not None and not raw_prices.empty and not existing.empty:
        _extend_point_in_time_factors(frame, existing, raw_prices)
    frame["trade_status"] = frame.get("trade_status", pd.Series(index=frame.index)).fillna("1")
    frame["trade_status"] = frame["trade_status"].astype(str).str.replace(".0", "", regex=False)
    for column in DAILY_COLUMNS:
        if column not in frame:
            frame[column] = pd.NA
    return (
        frame.loc[:, DAILY_COLUMNS]
        .dropna(subset=["date"])
        .sort_values("date", kind="stable")
        .drop_duplicates("date", keep="last")
        .reset_index(drop=True)
    )


def _extend_point_in_time_factors(
    frame: pd.DataFrame,
    existing: pd.DataFrame,
    raw_prices: pd.DataFrame,
) -> None:
    """Extend known fundamentals without mixing raw prices into qfq model history."""

    raw = raw_prices.loc[:, ["date", "close"]].copy()
    raw["date"] = pd.to_datetime(raw["date"], errors="coerce").dt.normalize()
    raw["close"] = pd.to_numeric(raw["close"], errors="coerce")
    raw = raw.dropna().sort_values("date").drop_duplicates("date", keep="last")
    raw_close = raw.set_index("date")["close"]
    for column in ("pb", "pe_ttm"):
        values = pd.to_numeric(existing.get(column), errors="coerce")
        known = existing.loc[values.notna(), ["date", column]].copy()
        if known.empty:
            continue
        known["date"] = pd.to_datetime(known["date"], errors="coerce").dt.normalize()
        anchor = known.sort_values("date").iloc[-1]
        anchor_raw = raw_close.get(anchor["date"])
        if anchor_raw is None or not pd.notna(anchor_raw) or float(anchor_raw) <= 0:
            continue
        new_mask = (
            frame["date"].gt(anchor["date"])
            & frame[column].isna()
            & frame["date"].isin(raw_close.index)
        )
        ratios = frame.loc[new_mask, "date"].map(raw_close) / float(anchor_raw)
        frame.loc[new_mask, column] = float(anchor[column]) * ratios.to_numpy()

    roe_values = pd.to_numeric(existing.get("roe"), errors="coerce")
    known_roe = existing.loc[
        roe_values.notna(), ["date", "roe", "roe_pub_date", "roe_stat_date"]
    ].copy()
    if known_roe.empty:
        return
    latest_roe = known_roe.assign(
        date=pd.to_datetime(known_roe["date"], errors="coerce")
    ).sort_values("date").iloc[-1]
    latest_roe_date = pd.Timestamp(latest_roe["date"]).normalize()
    new_mask = frame["date"].gt(latest_roe_date) & frame["roe"].isna()
    frame.loc[new_mask, "roe"] = float(latest_roe["roe"])
    frame.loc[new_mask, "roe_pub_date"] = latest_roe["roe_pub_date"]
    frame.loc[new_mask, "roe_stat_date"] = latest_roe["roe_stat_date"]


def _market_symbol(value: object) -> str:
    digits = _code(value)
    return f"sh.{digits}" if digits.startswith(("6", "9")) else f"sz.{digits}"


def _code(value: object) -> str:
    digits = "".join(character for character in str(value) if character.isdigit())
    if not digits:
        raise ValueError("Stock code must contain digits")
    return digits[-6:].zfill(6)
