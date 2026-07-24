"""Local valuation history reader and PB/ROE signal calculation."""

from __future__ import annotations

import csv
import math
import statistics
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Iterable
from zoneinfo import ZoneInfo

import pandas as pd

from quant_framework.data.market_repository import MarketDataRepository

from .models import QuoteSnapshot, SignalSnapshot, utc_now_iso


class ValuationHistory:
    def __init__(self, root: str | Path = "data/market/valuation_daily") -> None:
        self.root = Path(root)
        repository_root = self.root.parent if self.root.name in {"daily", "valuation_daily"} else self.root
        self.repository = MarketDataRepository(repository_root)

    def local_quotes(self, symbols: Iterable[str] | None = None) -> list[QuoteSnapshot]:
        quotes: list[QuoteSnapshot] = []
        names = self._load_name_map()
        sources = (
            self._all_rows()
            if symbols is None
            else [(symbol, self.rows_for(symbol)) for symbol in symbols]
        )
        for symbol, rows in sources:
            if not rows:
                continue
            latest = rows[-1]
            previous = rows[-2] if len(rows) > 1 else latest
            price = _float(latest.get("close"))
            previous_close = _float(previous.get("close"))
            change = price - previous_close if price is not None and previous_close is not None else None
            change_pct = change / previous_close * 100 if change is not None and previous_close else None
            code = _canonical_code(latest.get("symbol") or symbol)
            quotes.append(
                QuoteSnapshot(
                    code=code,
                    name=names.get(code, code),
                    price=price,
                    previous_close=previous_close,
                    change=change,
                    change_pct=change_pct,
                    open=_float(latest.get("open")),
                    high=_float(latest.get("high")),
                    low=_float(latest.get("low")),
                    volume=_float(latest.get("volume")),
                    amount=_float(latest.get("amount")),
                    source="local-cache",
                    quote_time=latest.get("date"),
                    received_at=utc_now_iso(),
                    market_status="historical",
                    is_stale=True,
                )
            )
        return quotes

    def file_versions(self) -> dict[str, int]:
        """Return lightweight versions for history files currently available."""

        csv_paths = sorted(self.root.glob("*.csv"))
        paths = csv_paths if csv_paths else sorted(self.repository.daily_dir.glob("*.parquet"))
        return {
            _canonical_code(path.stem): path.stat().st_mtime_ns
            for path in paths
            if _canonical_code(path.stem)
        }

    def name_map(self) -> dict[str, str]:
        """Read security names without loading every per-symbol history file."""

        return self._load_name_map()

    def _load_name_map(self) -> dict[str, str]:
        names: dict[str, str] = {}
        try:
            master = self.repository.load_security_master()
        except (FileNotFoundError, OSError, RuntimeError, ValueError):
            master = pd.DataFrame()
        for row in master.to_dict("records"):
            code = _canonical_code(row.get("code") or row.get("symbol"))
            name = str(row.get("code_name") or row.get("name") or "").strip()
            if code and name:
                names[code] = name

        pool_root = self.root.parent / "stock_pool"
        for path in sorted(pool_root.glob("*.csv")):
            try:
                with path.open(encoding="utf-8-sig", newline="") as handle:
                    rows = list(csv.DictReader(handle))
            except (OSError, csv.Error):
                continue
            for row in rows:
                code = _canonical_code(row.get("code") or row.get("symbol"))
                name = str(row.get("code_name") or row.get("name") or "").strip()
                if code and name:
                    names[code] = name
        return names

    def calculate_signal(
        self,
        quote: QuoteSnapshot,
        *,
        held: bool,
        period: int = 500,
        std_multiplier: float = 0.8,
        roe_buy: float = 10.0,
        roe_sell: float = 5.0,
    ) -> SignalSnapshot:
        rows = self.rows_for(quote.code)
        valid = [row for row in rows if _float(row.get("pb")) is not None]
        history_date = valid[-1].get("date") if valid else None
        base = {"code": quote.code, "history_date": history_date, "calculated_at": utc_now_iso()}
        if quote.is_stale:
            return SignalSnapshot(action="NO_DATA", reason="行情数据已过期", risk_status="STALE_QUOTE", **base)
        if quote.market_status == "suspended" or not quote.price or quote.price <= 0:
            return SignalSnapshot(action="NO_DATA", reason="停牌或无有效价格", risk_status="NO_PRICE", **base)
        if len(valid) < period:
            return SignalSnapshot(
                action="NO_DATA", reason=f"有效 PB 历史不足 {period} 个交易日", risk_status="INSUFFICIENT_HISTORY", **base
            )
        if not history_date or date.fromisoformat(history_date) < latest_required_history_day():
            return SignalSnapshot(action="NO_DATA", reason="历史估值未更新到上一交易日", risk_status="STALE_HISTORY", **base)

        window = valid[-period:]
        pbs = [_float(row.get("pb")) for row in window]
        pb_values = [value for value in pbs if value is not None]
        latest = window[-1]
        roe = _float(latest.get("roe"))
        last_close = _float(latest.get("close"))
        last_pb = _float(latest.get("pb"))
        if roe is None or not last_close or last_pb is None:
            return SignalSnapshot(action="NO_DATA", reason="缺少可用 ROE 或估值数据", risk_status="MISSING_FACTOR", **base)
        bps = last_close / last_pb
        current_pb = quote.price / bps
        middle = statistics.fmean(pb_values)
        std = statistics.pstdev(pb_values)
        lower = middle - std_multiplier * std
        upper = middle + std_multiplier * std

        if current_pb >= middle or roe < roe_sell:
            action = "SELL" if held else "WATCH"
            reason = "PB 回到中轨" if current_pb >= middle else "ROE 低于卖出阈值"
        elif current_pb < lower and roe > roe_buy:
            action = "HOLD" if held else "BUY"
            reason = "PB 跌破下轨且 ROE 高于买入阈值"
        else:
            action = "HOLD" if held else "WATCH"
            reason = "估值与盈利质量未同时触发交易条件"

        risk_status = "LIMIT_MOVE" if quote.change_pct is not None and abs(quote.change_pct) >= 9.8 else "OK"
        return SignalSnapshot(
            action=action,
            reason=reason,
            current_pb=current_pb,
            pb_lower=lower,
            pb_middle=middle,
            pb_upper=upper,
            distance_to_lower=current_pb - lower,
            distance_to_upper=upper - current_pb,
            roe=roe,
            risk_status=risk_status,
            executable_quantity=None,
            **base,
        )

    def series_for(self, code: str, limit: int = 600) -> dict[str, list]:
        rows = self.rows_for(code)[-limit:]
        return {
            "dates": [row.get("date") for row in rows],
            "close": [_float(row.get("close")) for row in rows],
            "pb": [_float(row.get("pb")) for row in rows],
            "roe": [_float(row.get("roe")) for row in rows],
        }

    def rows_for(self, code: str) -> list[dict[str, str]]:
        digits = _canonical_code(code)
        prefixes = ("sh", "sz") if digits.startswith(("6", "9")) else ("sz", "sh")
        for prefix in prefixes:
            path = self.root / f"{prefix}_{digits}.csv"
            if path.exists():
                return self._read_rows(path)
        for prefix in prefixes:
            try:
                frame = self.repository.load_daily(f"{prefix}.{digits}")
            except (FileNotFoundError, OSError, ValueError):
                continue
            return self._frame_to_rows(frame)
        return []

    def _all_rows(self) -> list[tuple[str, list[dict[str, object]]]]:
        csv_paths = sorted(self.root.glob("*.csv"))
        if csv_paths:
            return [(path.stem, self._read_rows(path)) for path in csv_paths]

        results: list[tuple[str, list[dict[str, object]]]] = []
        for symbol in self.repository.list_symbols():
            try:
                frame = self.repository.load_daily(symbol)
            except (FileNotFoundError, OSError, ValueError):
                continue
            results.append((symbol, self._frame_to_rows(frame)))
        return results

    @staticmethod
    def _frame_to_rows(frame: pd.DataFrame) -> list[dict[str, object]]:
        if frame.empty or "date" not in frame.columns:
            return []
        normalized = frame.copy()
        normalized["date"] = pd.to_datetime(normalized["date"], errors="coerce")
        normalized = normalized.dropna(subset=["date"]).sort_values("date", kind="stable")
        normalized = normalized.drop_duplicates("date", keep="last")
        normalized["date"] = normalized["date"].dt.strftime("%Y-%m-%d")
        return normalized.where(pd.notna(normalized), None).to_dict("records")

    @staticmethod
    def _read_rows(path: Path) -> list[dict[str, str]]:
        try:
            with path.open(encoding="utf-8-sig", newline="") as handle:
                rows = list(csv.DictReader(handle))
            return sorted((row for row in rows if row.get("date")), key=lambda row: row["date"])
        except (OSError, csv.Error):
            return []


def latest_completed_business_day(now: datetime | None = None) -> date:
    current = now or datetime.now(ZoneInfo("Asia/Shanghai"))
    candidate = current.date()
    if current.weekday() >= 5 or current.hour < 15:
        candidate -= timedelta(days=1)
    while candidate.weekday() >= 5:
        candidate -= timedelta(days=1)
    return candidate


def latest_required_history_day(now: datetime | None = None) -> date:
    """Return the prior business day required when a live quote supplies today's price."""

    current = now or datetime.now(ZoneInfo("Asia/Shanghai"))
    candidate = current.date() - timedelta(days=1)
    while candidate.weekday() >= 5:
        candidate -= timedelta(days=1)
    return candidate


def _canonical_code(value: object) -> str:
    text = str(value or "")
    digits = "".join(character for character in text if character.isdigit())
    return digits[-6:].zfill(6) if digits else ""


def _float(value: object) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None
