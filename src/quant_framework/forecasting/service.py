"""Daily rolling forecasts, versioned cache, and research recommendations."""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Iterable
from datetime import date, datetime, time, timedelta
import hashlib
import json
import math
import threading
from typing import Any, Protocol

import numpy as np
import pandas as pd

from zoneinfo import ZoneInfo

from quant_framework.dashboard.history import ValuationHistory
from quant_framework.trading_calendar import (
    latest_completed_trading_day,
    trading_sessions_after,
)

from .engine import FEATURE_COLUMNS, EngineOutput, ForecastEngine, build_forecast_engine


class ForecastRepository(Protocol):
    def list_quotes(self) -> list[Any]: ...
    def get_quote(self, code: str) -> Any | None: ...
    def list_signals(self, action: str | None = None) -> list[Any]: ...
    def get_signal(self, code: str) -> Any | None: ...
    def list_positions(self) -> list[Any]: ...
    def list_paper_positions(self) -> list[Any]: ...
    def set_job(self, name: str, status: str, **values: Any) -> None: ...
    def get_job(self, name: str) -> dict | None: ...
    def upsert_forecast(self, payload: dict, input_hash: str) -> None: ...
    def get_cached_forecast(
        self,
        *,
        code: str,
        data_as_of: str,
        model: str,
        model_revision: str,
        horizon: int,
        lookback: int,
        input_hash: str,
    ) -> dict | None: ...
    def latest_forecast(self, code: str, as_of: str | None = None) -> dict | None: ...
    def list_latest_forecasts(self, as_of: str | None = None) -> list[dict]: ...
    def list_forecast_history(self, code: str) -> list[dict]: ...


class DailyForecastCoordinator:
    """Compute each symbol once per input revision and retain daily snapshots."""

    def __init__(
        self,
        repository: ForecastRepository,
        history: ValuationHistory,
        engine: ForecastEngine | None = None,
        now: Callable[[], datetime] | datetime | None = None,
    ) -> None:
        self.repository = repository
        self.history = history
        self.engine = engine or build_forecast_engine()
        self._now = now
        self._lock = threading.Lock()

    def refresh(
        self,
        codes: Iterable[str] | None = None,
        *,
        limit: int = 20,
        horizon: int = 5,
        lookback: int = 256,
        force: bool = False,
        as_of: str | date | None = None,
    ) -> dict:
        _validate_request(limit=limit, horizon=horizon, lookback=lookback)
        selected = self._select_codes(codes, limit)
        started_at = self._now_iso()
        with self._lock:
            self.repository.set_job(
                "forecast_roll",
                "running",
                detail=f"正在计算 {len(selected)} 只股票的滚动预测",
                last_started_at=started_at,
            )
            items = [
                self._refresh_one(
                    code,
                    horizon=horizon,
                    lookback=lookback,
                    force=force,
                    as_of=as_of,
                )
                for code in selected
            ]
            ready = sum(item["forecast"]["status"] == "ready" for item in items)
            errors = sum(item["forecast"]["status"] in {"error", "unavailable"} for item in items)
            status = "ok" if ready == len(items) and items else "degraded"
            detail = f"已更新 {len(items)} 只，Kronos 就绪 {ready} 只"
            if errors:
                detail += f"，不可用 {errors} 只"
            finished_at = self._now_iso()
            self.repository.set_job(
                "forecast_roll",
                status,
                detail=detail,
                last_started_at=started_at,
                last_success_at=finished_at if items else None,
            )
        return self._response(items, status=status, updated_at=finished_at)

    def recommendations(
        self,
        *,
        limit: int = 50,
        action: str | None = None,
        as_of: str | date | None = None,
    ) -> dict:
        if limit < 1 or limit > 200:
            raise ValueError("limit must be between 1 and 200")
        target = _date_text(as_of)
        forecasts = self.repository.list_latest_forecasts(target)
        if target is None:
            current_session = latest_completed_trading_day(self._current_time()).isoformat()
            forecasts = [
                payload
                for payload in forecasts
                if payload.get("data_as_of") == current_session
            ]
        items = [
            self._recommendation(
                self._with_freshness(payload, as_of=as_of),
                cache_hit=False,
                as_of=as_of,
            )
            for payload in forecasts
        ]
        if action:
            requested = action.upper()
            items = [item for item in items if item["action"] == requested]
        items.sort(
            key=lambda item: (
                item["forecast"]["status"] == "ready",
                item["action"] != "NO_DATA",
                item["score"],
            ),
            reverse=True,
        )
        job = self.repository.get_job("forecast_roll") or {}
        return self._response(
            items[:limit],
            status=str(job.get("status") or "idle"),
            updated_at=max(
                (item["forecast"]["generated_at"] for item in items),
                default=None,
            ),
        )

    def recommendation_for(
        self,
        code: str,
        *,
        as_of: str | date | None = None,
    ) -> dict | None:
        payload = self.repository.latest_forecast(_canonical_code(code), _date_text(as_of))
        return (
            self._recommendation(
                self._with_freshness(payload, as_of=as_of),
                cache_hit=False,
                as_of=as_of,
            )
            if payload
            else None
        )

    def forecast_history(self, code: str) -> dict:
        items = self.repository.list_forecast_history(_canonical_code(code))
        return {"items": items, "total": len(items)}

    def select_codes(self, codes: Iterable[str] | None = None, *, limit: int = 20) -> list[str]:
        if limit < 1 or limit > 100:
            raise ValueError("limit must be between 1 and 100")
        return self._select_codes(codes, limit)

    def _refresh_one(
        self,
        code: str,
        *,
        horizon: int,
        lookback: int,
        force: bool,
        as_of: str | date | None,
    ) -> dict:
        canonical = _canonical_code(code)
        try:
            raw = self.history.repository.load_daily(canonical)
            frame = _prepare_history(raw, as_of=as_of, lookback=lookback)
            data_as_of = pd.Timestamp(frame["date"].iloc[-1]).date().isoformat()
            input_hash = _input_hash(frame)
            cached = None if force else self.repository.get_cached_forecast(
                code=canonical,
                data_as_of=data_as_of,
                model=self.engine.model_name,
                model_revision=self.engine.model_revision,
                horizon=horizon,
                lookback=lookback,
                input_hash=input_hash,
            )
            if cached is not None:
                return self._recommendation(
                    self._with_freshness(cached, as_of=as_of),
                    cache_hit=True,
                    as_of=as_of,
                )

            future_dates = future_trading_sessions(data_as_of, horizon)
            result = self.engine.predict(frame, future_dates)
            payload = self._payload(
                canonical,
                frame,
                future_dates,
                result,
                horizon=horizon,
                lookback=lookback,
                input_hash=input_hash,
                as_of=as_of,
            )
            if result.status == "ready":
                self.repository.upsert_forecast(payload, input_hash)
            return self._recommendation(payload, cache_hit=False, as_of=as_of)
        except Exception as exc:  # noqa: BLE001 - one symbol cannot abort the daily roll.
            payload = self._unavailable_payload(
                canonical,
                horizon=horizon,
                lookback=lookback,
                detail=f"{type(exc).__name__}: {exc}",
            )
            return self._recommendation(payload, cache_hit=False, as_of=as_of)

    def _payload(
        self,
        code: str,
        frame: pd.DataFrame,
        future_dates: pd.DatetimeIndex,
        result: EngineOutput,
        *,
        horizon: int,
        lookback: int,
        input_hash: str,
        as_of: str | date | None,
    ) -> dict:
        data_as_of = pd.Timestamp(frame["date"].iloc[-1]).date()
        last_close = float(frame["close"].iloc[-1])
        predicted_close = float(result.points["close"].iloc[-1])
        predicted_return = (predicted_close / last_close - 1) * 100
        historical_returns = frame["close"].pct_change().replace([np.inf, -np.inf], np.nan).dropna().tail(60)
        volatility = float(historical_returns.std(ddof=0) * math.sqrt(horizon) * 100)
        quote = self.repository.get_quote(code)
        signal = self.repository.get_signal(code)
        historical = as_of is not None
        quote_observed_at = getattr(quote, "quote_time", None)
        signal_observed_at = getattr(signal, "calculated_at", None)
        snapshot_valid = (
            not historical
            and self._observation_on_or_before(quote_observed_at, data_as_of)
            and self._observation_on_or_before(signal_observed_at, data_as_of)
        )
        signal_action = (
            str(getattr(signal, "action", "NO_DATA")) if snapshot_valid else "NO_DATA"
        )
        signal_risk_status = (
            str(getattr(signal, "risk_status", "OK"))
            if snapshot_valid
            else "FUTURE_OBSERVATION_EXCLUDED"
        )
        name = str(getattr(quote, "name", code))
        quote_stale = True if historical or not snapshot_valid else self._quote_is_stale(quote)
        points = []
        for forecast_date, row in result.points.iterrows():
            points.append(
                {
                    "date": pd.Timestamp(forecast_date).date().isoformat(),
                    **{
                        column: _finite_float(row[column])
                        for column in FEATURE_COLUMNS
                    },
                }
            )
        payload = {
            "code": code,
            "name": name,
            "status": result.status,
            "base_status": result.status,
            "engine": result.engine,
            "model": result.model,
            "model_revision": result.model_revision,
            "cache_model": self.engine.model_name,
            "cache_model_revision": self.engine.model_revision,
            "data_as_of": data_as_of.isoformat(),
            "generated_at": self._now_iso(),
            "horizon": horizon,
            "lookback": lookback,
            "observed_rows": len(frame),
            "input_hash": input_hash,
            "current_price": last_close,
            "predicted_return_pct": _finite_float(predicted_return),
            "predicted_volatility_pct": _finite_float(volatility),
            "detail": result.detail,
            "signal_action": signal_action,
            "signal_risk_status": signal_risk_status,
            "quote_observed_at": quote_observed_at,
            "signal_observed_at": signal_observed_at,
            "quote_stale": quote_stale,
            "points": points,
            "cache_hit": False,
        }
        return self._with_freshness(payload, as_of=as_of)

    def _unavailable_payload(
        self,
        code: str,
        *,
        horizon: int,
        lookback: int,
        detail: str,
    ) -> dict:
        return {
            "code": code,
            "status": "unavailable",
            "base_status": "unavailable",
            "engine": self.engine.engine_name,
            "model": self.engine.model_name,
            "model_revision": self.engine.model_revision,
            "cache_model": self.engine.model_name,
            "cache_model_revision": self.engine.model_revision,
            "data_as_of": None,
            "generated_at": self._now_iso(),
            "horizon": horizon,
            "lookback": lookback,
            "input_hash": "",
            "current_price": None,
            "predicted_return_pct": None,
            "predicted_volatility_pct": None,
            "detail": detail,
            "signal_action": "NO_DATA",
            "signal_risk_status": "FORECAST_UNAVAILABLE",
            "quote_observed_at": None,
            "signal_observed_at": None,
            "quote_stale": True,
            "points": [],
            "cache_hit": False,
        }

    def _recommendation(
        self,
        payload: dict,
        *,
        cache_hit: bool,
        as_of: str | date | None,
    ) -> dict:
        code = _canonical_code(payload.get("code", ""))
        if as_of is None:
            quote = self.repository.get_quote(code)
            signal = self.repository.get_signal(code)
            signal_action = str(getattr(signal, "action", "NO_DATA"))
            signal_risk_status = str(getattr(signal, "risk_status", "OK"))
            name = str(getattr(quote, "name", payload.get("name") or code))
            quote_stale = self._quote_is_stale(quote)
        else:
            snapshot_valid = self._historical_observations_valid(payload, as_of)
            signal_action = (
                str(payload.get("signal_action") or "NO_DATA")
                if snapshot_valid
                else "NO_DATA"
            )
            signal_risk_status = (
                str(payload.get("signal_risk_status") or "UNKNOWN")
                if snapshot_valid
                else "FUTURE_OBSERVATION_EXCLUDED"
            )
            name = str(payload.get("name") or code)
            quote_stale = bool(payload.get("quote_stale", True)) or not snapshot_valid
        status = str(payload.get("status") or "unavailable")
        engine = str(payload.get("engine") or "unknown")
        predicted_return = _optional_float(payload.get("predicted_return_pct"))
        volatility = _optional_float(payload.get("predicted_volatility_pct"))
        score = 0.0
        confidence = 0.0
        risk_flags: list[str] = []

        if status == "stale":
            action = "NO_DATA"
            reason = "日线数据未更新到最近完成交易日，暂停量化建议。"
            risk_flags.append("STALE_HISTORY")
        elif status in {"error", "unavailable"} or predicted_return is None:
            action = "NO_DATA"
            reason = "预测输入或模型不可用，未生成量化建议。"
            risk_flags.append("FORECAST_UNAVAILABLE")
        elif quote_stale:
            action = "NO_DATA"
            reason = "行情快照未更新到最近完成交易日，暂停量化建议。"
            risk_flags.append("STALE_QUOTE")
        elif signal_action == "NO_DATA":
            action = "NO_DATA"
            reason = "估值或盈利质量信号不可用，暂停量化建议。"
            risk_flags.append("VALUATION_SIGNAL_UNAVAILABLE")
        elif signal_risk_status not in {"", "OK"}:
            action = "NO_DATA"
            reason = f"估值信号风险状态为 {signal_risk_status}，暂停量化建议。"
            risk_flags.append(f"SIGNAL_RISK_{signal_risk_status}")
        elif engine != "kronos" or status != "ready":
            action = "WATCH"
            reason = "当前展示确定性基线预测；Kronos 未就绪，因此不生成买卖建议。"
            confidence = 0.25
            risk_flags.append("MODEL_FALLBACK")
        else:
            volatility_value = max(volatility or 0.0, 0.75)
            risk_adjusted = predicted_return / volatility_value
            forecast_component = math.tanh(risk_adjusted)
            signal_component = {
                "BUY": 0.7,
                "HOLD": 0.3,
                "WATCH": 0.0,
                "SELL": -0.7,
                "NO_DATA": 0.0,
            }.get(signal_action, 0.0)
            combined = 0.75 * forecast_component + 0.25 * signal_component
            score = round(combined * 100, 1)
            confidence = round(
                min(0.9, 0.45 + min(abs(risk_adjusted), 1.0) * 0.3 + (0.1 if signal_action != "NO_DATA" else 0.0)),
                2,
            )
            if score >= 35 and predicted_return >= 1:
                action = "BUY"
            elif score <= -35 and predicted_return <= -1:
                action = "SELL"
            elif signal_action == "HOLD":
                action = "HOLD"
            else:
                action = "WATCH"
            reason = (
                f"Kronos 预计未来 {int(payload.get('horizon') or 0)} 个交易日"
                f"收益 {predicted_return:+.2f}%，同期历史波动约 {volatility_value:.2f}%；"
                f"估值信号为 {signal_action}。"
            )
            if volatility_value >= 8:
                risk_flags.append("HIGH_VOLATILITY")

        forecast = dict(payload)
        forecast["cache_hit"] = cache_hit
        forecast.pop("input_hash", None)
        forecast.pop("cache_model", None)
        forecast.pop("cache_model_revision", None)
        forecast.pop("base_status", None)
        forecast.pop("signal_action", None)
        forecast.pop("signal_risk_status", None)
        forecast.pop("quote_observed_at", None)
        forecast.pop("signal_observed_at", None)
        forecast.pop("quote_stale", None)
        forecast.pop("name", None)
        return {
            "code": code,
            "name": name,
            "action": action,
            "score": score,
            "confidence": confidence,
            "reason": reason,
            "risk_flags": risk_flags,
            "current_price": _optional_float(payload.get("current_price")),
            "signal": signal_action,
            "forecast": forecast,
        }

    def _with_freshness(
        self,
        payload: dict,
        *,
        as_of: str | date | None,
    ) -> dict:
        refreshed = dict(payload)
        base_status = str(refreshed.get("base_status") or refreshed.get("status") or "unavailable")
        if base_status == "stale":
            base_status = "ready" if refreshed.get("engine") == "kronos" else "degraded"
        refreshed["base_status"] = base_status
        data_as_of = refreshed.get("data_as_of")
        if data_as_of:
            reference = self._current_time()
            if as_of is not None:
                target = pd.Timestamp(as_of).date()
                reference = datetime.combine(target, time(16), tzinfo=ZoneInfo("Asia/Shanghai"))
            required = latest_completed_trading_day(reference)
            refreshed["status"] = (
                "stale"
                if pd.Timestamp(data_as_of).date() < required
                else base_status
            )
        return refreshed

    def _quote_is_stale(self, quote: Any | None) -> bool:
        if quote is None or bool(getattr(quote, "is_stale", True)):
            return True
        quote_time = getattr(quote, "quote_time", None)
        if not quote_time:
            return True
        try:
            quoted_at = pd.Timestamp(quote_time).to_pydatetime()
        except (TypeError, ValueError):
            return True
        current = self._current_time()
        if quoted_at.tzinfo is None:
            quoted_at = quoted_at.replace(tzinfo=current.tzinfo)
        elif current.tzinfo is not None:
            quoted_at = quoted_at.astimezone(current.tzinfo)
        if quoted_at.date() < latest_completed_trading_day(current):
            return True
        return (
            str(getattr(quote, "market_status", "")) == "trading"
            and current - quoted_at > timedelta(seconds=45)
        )

    @staticmethod
    def _observation_on_or_before(value: object, target: date) -> bool:
        if not value:
            return False
        try:
            return pd.Timestamp(value).date() <= target
        except (TypeError, ValueError):
            return False

    def _historical_observations_valid(
        self,
        payload: dict,
        as_of: str | date,
    ) -> bool:
        target = pd.Timestamp(as_of).date()
        return self._observation_on_or_before(
            payload.get("quote_observed_at"), target
        ) and self._observation_on_or_before(
            payload.get("signal_observed_at"), target
        )

    def _select_codes(self, codes: Iterable[str] | None, limit: int) -> list[str]:
        if codes:
            return list(dict.fromkeys(_canonical_code(code) for code in codes))[:limit]

        selected: list[str] = []
        selected.extend(_canonical_code(row["code"]) for row in self.repository.list_positions())
        selected.extend(_canonical_code(row["code"]) for row in self.repository.list_paper_positions())
        signal_priority = {"BUY": 0, "HOLD": 1, "WATCH": 2, "SELL": 3, "NO_DATA": 4}
        signals = sorted(
            self.repository.list_signals(),
            key=lambda item: (signal_priority.get(str(item.action), 9), item.code),
        )
        selected.extend(_canonical_code(item.code) for item in signals)
        quotes = sorted(
            self.repository.list_quotes(),
            key=lambda item: float(item.amount or 0),
            reverse=True,
        )
        selected.extend(_canonical_code(item.code) for item in quotes)
        if not selected:
            selected.extend(_canonical_code(symbol) for symbol in self.history.repository.list_symbols(limit=limit))
        return list(dict.fromkeys(selected))[:limit]

    def _response(self, items: list[dict], *, status: str, updated_at: str | None) -> dict:
        summary = Counter(item["action"] for item in items)
        ready = sum(item["forecast"]["status"] == "ready" for item in items)
        model_status = (
            "ready"
            if items and ready == len(items)
            else "degraded"
            if ready
            else status
        )
        return {
            "status": status,
            "count": len(items),
            "items": items,
            "total": len(items),
            "updated_at": updated_at,
            "summary": {
                action: int(summary.get(action, 0))
                for action in ("BUY", "SELL", "HOLD", "WATCH", "NO_DATA")
            },
            "model": {
                "engine": self.engine.engine_name,
                "model": self.engine.model_name,
                "model_revision": self.engine.model_revision,
                "status": model_status,
            },
        }

    def _current_time(self) -> datetime:
        if callable(self._now):
            return self._now()
        if isinstance(self._now, datetime):
            return self._now
        return datetime.now().astimezone()

    def _now_iso(self) -> str:
        return self._current_time().isoformat(timespec="seconds")


def future_trading_sessions(after: str | date, horizon: int) -> pd.DatetimeIndex:
    return trading_sessions_after(after, horizon)


def _prepare_history(
    raw: pd.DataFrame,
    *,
    as_of: str | date | None,
    lookback: int,
) -> pd.DataFrame:
    required = {"date", *FEATURE_COLUMNS}
    missing = sorted(required.difference(raw.columns))
    if missing:
        raise ValueError(f"History is missing forecast columns: {missing}")
    frame = raw.copy()
    frame["date"] = pd.to_datetime(frame["date"], errors="coerce")
    target = _date_text(as_of)
    if target:
        frame = frame[frame["date"] <= pd.Timestamp(target)]
    if "trade_status" in frame:
        frame = frame[frame["trade_status"].astype(str).str.strip().eq("1")]
    frame[list(FEATURE_COLUMNS)] = frame[list(FEATURE_COLUMNS)].apply(pd.to_numeric, errors="coerce")
    numeric = frame[list(FEATURE_COLUMNS)].to_numpy(dtype=float)
    valid = np.isfinite(numeric).all(axis=1)
    valid &= frame[["open", "high", "low", "close"]].gt(0).all(axis=1).to_numpy()
    valid &= frame[["volume", "amount"]].ge(0).all(axis=1).to_numpy()
    frame = frame.loc[frame["date"].notna() & valid, ["date", *FEATURE_COLUMNS]]
    frame = frame.sort_values("date", kind="stable").drop_duplicates("date", keep="last").tail(lookback)
    if len(frame) < min(64, lookback):
        raise ValueError(f"At least {min(64, lookback)} valid rows are required for forecasting.")
    return frame.reset_index(drop=True)


def _input_hash(frame: pd.DataFrame) -> str:
    records = frame.assign(date=frame["date"].dt.strftime("%Y-%m-%d")).to_dict("records")
    encoded = json.dumps(records, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _validate_request(*, limit: int, horizon: int, lookback: int) -> None:
    if limit < 1 or limit > 100:
        raise ValueError("limit must be between 1 and 100")
    if horizon < 1 or horizon > 20:
        raise ValueError("horizon must be between 1 and 20")
    if lookback < 64 or lookback > 512:
        raise ValueError("lookback must be between 64 and 512")


def _canonical_code(value: object) -> str:
    digits = "".join(character for character in str(value or "") if character.isdigit())
    if not digits:
        raise ValueError("Stock code must contain digits.")
    return digits[-6:].zfill(6)


def _date_text(value: str | date | None) -> str | None:
    if value is None:
        return None
    return pd.Timestamp(value).date().isoformat()


def _finite_float(value: object) -> float:
    number = float(value)
    if not math.isfinite(number):
        raise ValueError("Forecast value must be finite.")
    return number


def _optional_float(value: object) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None
