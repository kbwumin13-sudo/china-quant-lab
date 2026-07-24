"""Forecast engines with an optional Kronos implementation."""

from __future__ import annotations

from contextlib import redirect_stdout
from dataclasses import dataclass
import io
import math
import os
from pathlib import Path
from typing import Protocol

import numpy as np
import pandas as pd


FEATURE_COLUMNS = ("open", "high", "low", "close", "volume", "amount")
DEFAULT_MODEL = "NeoQuasar/Kronos-small"
DEFAULT_MODEL_REVISION = "901c26c1332695a2a8f243eb2f37243a37bea320"
DEFAULT_TOKENIZER = "NeoQuasar/Kronos-Tokenizer-base"
DEFAULT_TOKENIZER_REVISION = "0e0117387f39004a9016484a186a908917e22426"


@dataclass(frozen=True)
class EngineOutput:
    points: pd.DataFrame
    engine: str
    model: str
    model_revision: str
    status: str
    detail: str | None = None


class ForecastEngine(Protocol):
    @property
    def engine_name(self) -> str: ...

    @property
    def model_name(self) -> str: ...

    @property
    def model_revision(self) -> str: ...

    def predict(
        self,
        frame: pd.DataFrame,
        future_dates: pd.DatetimeIndex,
    ) -> EngineOutput: ...


class KronosForecastEngine:
    """Lazy Kronos loader so the dashboard remains usable without ML extras."""

    def __init__(
        self,
        *,
        model: str = DEFAULT_MODEL,
        model_revision: str = DEFAULT_MODEL_REVISION,
        tokenizer: str = DEFAULT_TOKENIZER,
        tokenizer_revision: str = DEFAULT_TOKENIZER_REVISION,
        device: str | None = None,
        max_context: int = 512,
        model_home: str | Path | None = None,
    ) -> None:
        self._model_name = model
        self._model_revision = model_revision
        self.tokenizer_name = tokenizer
        self.tokenizer_revision = tokenizer_revision
        self.device = device or os.getenv("QUANT_KRONOS_DEVICE") or None
        self.max_context = max_context
        self.model_home = Path(
            model_home or os.getenv("QUANT_KRONOS_HOME") or "data/models/kronos"
        )
        self._predictor = None
        self._torch = None

    @property
    def engine_name(self) -> str:
        return "kronos"

    @property
    def model_name(self) -> str:
        return self._model_name

    @property
    def model_revision(self) -> str:
        return self._model_revision

    def _load(self) -> None:
        if self._predictor is not None:
            return
        try:
            import torch
            from quant_framework.vendor.kronos import Kronos, KronosPredictor, KronosTokenizer
        except ImportError as exc:
            raise RuntimeError(
                "Kronos dependencies are not installed; install quant-framework[kronos]."
            ) from exc

        tokenizer_source = self._asset_source("tokenizer", self.tokenizer_name)
        model_source = self._asset_source("model", self.model_name)
        try:
            with redirect_stdout(io.StringIO()):
                tokenizer = KronosTokenizer.from_pretrained(
                    tokenizer_source,
                    revision=None if tokenizer_source != self.tokenizer_name else self.tokenizer_revision,
                )
                model = Kronos.from_pretrained(
                    model_source,
                    revision=None if model_source != self.model_name else self.model_revision,
                )
        except TypeError as exc:
            raise RuntimeError(
                "Pinned Kronos assets could not be initialized. Check Hub connectivity or "
                "place config.json and model.safetensors under QUANT_KRONOS_HOME/{model,tokenizer}."
            ) from exc
        tokenizer.eval()
        model.eval()
        self._predictor = KronosPredictor(
            model,
            tokenizer,
            device=self.device,
            max_context=self.max_context,
        )
        self._torch = torch

    def _asset_source(self, directory: str, repository: str) -> str:
        local = self.model_home / directory
        required = (local / "config.json", local / "model.safetensors")
        return str(local) if all(path.is_file() for path in required) else repository

    def predict(
        self,
        frame: pd.DataFrame,
        future_dates: pd.DatetimeIndex,
    ) -> EngineOutput:
        prepared = _validate_input(frame)
        if len(prepared) > self.max_context:
            prepared = prepared.tail(self.max_context).reset_index(drop=True)
        self._load()
        assert self._predictor is not None and self._torch is not None

        x_timestamps = pd.Series(pd.to_datetime(prepared["date"]), name="timestamps")
        y_timestamps = pd.Series(pd.to_datetime(future_dates), name="timestamps")
        with self._torch.inference_mode():
            predicted = self._predictor.predict(
                df=prepared[list(FEATURE_COLUMNS)].reset_index(drop=True),
                x_timestamp=x_timestamps.reset_index(drop=True),
                y_timestamp=y_timestamps.reset_index(drop=True),
                pred_len=len(future_dates),
                T=1.0,
                top_k=1,
                top_p=1.0,
                sample_count=1,
                verbose=False,
            )
        points = predicted.loc[:, list(FEATURE_COLUMNS)].copy()
        points.index = future_dates
        _validate_output(points, len(future_dates))
        return EngineOutput(
            points=points,
            engine=self.engine_name,
            model=self.model_name,
            model_revision=self.model_revision,
            status="ready",
        )


class BaselineForecastEngine:
    """Deterministic drift baseline used only as a visibly degraded fallback."""

    @property
    def engine_name(self) -> str:
        return "baseline"

    @property
    def model_name(self) -> str:
        return "deterministic-drift"

    @property
    def model_revision(self) -> str:
        return "1"

    def predict(
        self,
        frame: pd.DataFrame,
        future_dates: pd.DatetimeIndex,
    ) -> EngineOutput:
        prepared = _validate_input(frame)
        closes = prepared["close"].astype(float)
        log_returns = np.log(closes / closes.shift(1)).replace([np.inf, -np.inf], np.nan).dropna()
        recent = log_returns.tail(60)
        drift = float(np.clip(recent.mean() if len(recent) else 0.0, -0.03, 0.03))
        volatility = float(np.clip(recent.std(ddof=0) if len(recent) else 0.01, 0.002, 0.08))
        median_volume = float(prepared["volume"].tail(20).median())
        previous_close = float(closes.iloc[-1])
        rows: list[dict[str, float]] = []
        for step, _ in enumerate(future_dates, start=1):
            close = previous_close * math.exp(drift)
            spread = volatility * close * 0.6
            open_price = previous_close
            high = max(open_price, close) + spread
            low = max(min(open_price, close) - spread, close * 0.01)
            amount = median_volume * (open_price + high + low + close) / 4
            rows.append(
                {
                    "open": open_price,
                    "high": high,
                    "low": low,
                    "close": close,
                    "volume": median_volume,
                    "amount": amount,
                }
            )
            previous_close = close
        points = pd.DataFrame(rows, index=future_dates, columns=FEATURE_COLUMNS)
        _validate_output(points, len(future_dates))
        return EngineOutput(
            points=points,
            engine=self.engine_name,
            model=self.model_name,
            model_revision=self.model_revision,
            status="degraded",
            detail="Kronos is unavailable; deterministic baseline shown without trade advice.",
        )


class AutoForecastEngine:
    """Prefer Kronos and fall back without taking down the application."""

    def __init__(
        self,
        primary: ForecastEngine | None = None,
        fallback: ForecastEngine | None = None,
    ) -> None:
        self.primary = primary or KronosForecastEngine()
        self.fallback = fallback or BaselineForecastEngine()

    @property
    def engine_name(self) -> str:
        return self.primary.engine_name

    @property
    def model_name(self) -> str:
        return self.primary.model_name

    @property
    def model_revision(self) -> str:
        return self.primary.model_revision

    def predict(
        self,
        frame: pd.DataFrame,
        future_dates: pd.DatetimeIndex,
    ) -> EngineOutput:
        try:
            return self.primary.predict(frame, future_dates)
        except Exception as exc:  # noqa: BLE001 - the documented fallback keeps the dashboard online.
            fallback = self.fallback.predict(frame, future_dates)
            return EngineOutput(
                points=fallback.points,
                engine=fallback.engine,
                model=fallback.model,
                model_revision=fallback.model_revision,
                status="degraded",
                detail=f"Kronos unavailable: {type(exc).__name__}: {exc}",
            )


def build_forecast_engine(mode: str | None = None) -> ForecastEngine:
    selected = (mode or os.getenv("QUANT_FORECAST_ENGINE") or "auto").lower()
    if selected == "baseline":
        return BaselineForecastEngine()
    if selected == "kronos":
        return KronosForecastEngine()
    if selected == "auto":
        return AutoForecastEngine()
    raise ValueError(f"Unsupported forecast engine: {selected}")


def _validate_input(frame: pd.DataFrame) -> pd.DataFrame:
    required = {"date", *FEATURE_COLUMNS}
    missing = sorted(required.difference(frame.columns))
    if missing:
        raise ValueError(f"Forecast input is missing columns: {missing}")
    prepared = frame.loc[:, ["date", *FEATURE_COLUMNS]].copy()
    prepared["date"] = pd.to_datetime(prepared["date"], errors="coerce")
    prepared[list(FEATURE_COLUMNS)] = prepared[list(FEATURE_COLUMNS)].apply(
        pd.to_numeric,
        errors="coerce",
    )
    values = prepared[list(FEATURE_COLUMNS)].to_numpy(dtype=float)
    valid = np.isfinite(values).all(axis=1)
    valid &= prepared[["open", "high", "low", "close"]].gt(0).all(axis=1).to_numpy()
    valid &= prepared[["volume", "amount"]].ge(0).all(axis=1).to_numpy()
    prepared = prepared.loc[prepared["date"].notna() & valid]
    prepared = prepared.sort_values("date", kind="stable").drop_duplicates("date", keep="last")
    if len(prepared) < 32:
        raise ValueError("Forecast input requires at least 32 valid trading rows.")
    return prepared.reset_index(drop=True)


def _validate_output(points: pd.DataFrame, horizon: int) -> None:
    if len(points) != horizon or list(points.columns) != list(FEATURE_COLUMNS):
        raise ValueError("Forecast output shape does not match the requested horizon.")
    values = points.to_numpy(dtype=float)
    if not np.isfinite(values).all():
        raise ValueError("Forecast output contains non-finite values.")
    if (points[["open", "high", "low", "close"]] <= 0).any().any():
        raise ValueError("Forecast output contains non-positive prices.")
