"""FastAPI application factory for the local dashboard."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from typing import Annotated

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from quant_framework.forecasting import ForecastEngine

from .history import ValuationHistory
from .provider import AkShareMarketProvider, FallbackMarketProvider, MarketProvider, SinaBaoStockMarketProvider
from .repository import DashboardRepository
from .service import DashboardService


class PositionCreate(BaseModel):
    code: str = Field(pattern=r"^\d{6}$")
    name: str = Field(min_length=1, max_length=80)
    quantity: int = Field(gt=0)
    cost: float = Field(gt=0)
    buy_date: str


class PositionUpdate(BaseModel):
    code: str | None = Field(default=None, pattern=r"^\d{6}$")
    name: str | None = Field(default=None, min_length=1, max_length=80)
    quantity: int | None = Field(default=None, gt=0)
    cost: float | None = Field(default=None, gt=0)
    buy_date: str | None = None


class PaperConfigUpdate(BaseModel):
    enabled: bool


class ForecastRefresh(BaseModel):
    codes: list[str] | None = None
    limit: int = Field(default=20, ge=1, le=100)
    horizon: int = Field(default=5, ge=1, le=20)
    lookback: int = Field(default=256, ge=64, le=512)
    force: bool = False
    as_of: str | None = None


def create_app(
    *,
    database_path: str | Path = "data/dashboard/dashboard.sqlite3",
    provider: MarketProvider | None = None,
    history_dir: str | Path = "data/market/valuation_daily",
    outputs_dir: str | Path = "outputs",
    static_dir: str | Path | None = None,
    auto_refresh: bool = True,
    forecast_engine: ForecastEngine | None = None,
) -> FastAPI:
    repository = DashboardRepository(database_path)
    service = DashboardService(
        repository,
        provider or FallbackMarketProvider(SinaBaoStockMarketProvider(), AkShareMarketProvider()),
        history=ValuationHistory(history_dir),
        outputs_dir=outputs_dir,
        forecast_engine=forecast_engine,
    )
    service.bootstrap_local_cache()

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        tasks: list[asyncio.Task] = []
        if auto_refresh:
            tasks = [
                asyncio.create_task(_refresh_loop(service)),
                asyncio.create_task(_forecast_loop(service)),
            ]
        try:
            yield
        finally:
            for task in tasks:
                task.cancel()
            for task in tasks:
                with suppress(asyncio.CancelledError):
                    await task

    app = FastAPI(title="全 A 股量化信号看板", version="0.1.0", lifespan=lifespan)
    app.state.dashboard_service = service

    @app.get("/api/market")
    def market(
        page: int = Query(1, ge=1),
        page_size: int = Query(50, ge=1, le=200),
        search: str | None = None,
        sort_by: str = "change_pct",
        sort_order: str = "desc",
        industry: str | None = None,
        direction: str | None = None,
        signal: str | None = None,
        data_status: str | None = None,
    ) -> dict:
        return service.market(
            page=page, page_size=page_size, search=search, sort_by=sort_by,
            sort_order=sort_order, industry=industry, direction=direction,
            signal=signal, data_status=data_status,
        )

    @app.get("/api/stocks/{code}")
    def stock(code: str) -> dict:
        result = service.stock_detail(code)
        if result is None:
            raise HTTPException(status_code=404, detail="股票不存在")
        return result

    @app.get("/api/signals")
    def signals(action: str | None = None) -> dict:
        return service.signals(action)

    @app.get("/api/recommendations")
    def recommendations(
        limit: int = Query(50, ge=1, le=200),
        action: str | None = None,
        as_of: str | None = None,
    ) -> dict:
        try:
            return service.recommendations(limit=limit, action=action, as_of=as_of)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @app.post("/api/forecasts/refresh")
    def refresh_forecasts(payload: ForecastRefresh) -> dict:
        try:
            values = _model_values(payload)
            return service.refresh_forecasts(**values)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @app.get("/api/forecasts/{code}/history")
    def forecast_history(code: str) -> dict:
        try:
            return service.forecast_history(code)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @app.get("/api/portfolio")
    def portfolio() -> dict:
        items = service.portfolio()
        return {"items": items, "total": len(items)}

    @app.post("/api/portfolio", status_code=201)
    def create_position(payload: PositionCreate) -> dict:
        try:
            return service.create_position(_model_values(payload))
        except (ValueError, TypeError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @app.patch("/api/portfolio/{position_id}")
    def update_position(position_id: int, payload: PositionUpdate) -> dict:
        try:
            return service.update_position(position_id, _model_values(payload, exclude_none=True))
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="持仓不存在") from exc
        except (ValueError, TypeError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @app.delete("/api/portfolio/{position_id}", status_code=204)
    def delete_position(position_id: int) -> None:
        try:
            repository.delete_position(position_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="持仓不存在") from exc

    @app.get("/api/backtests")
    def backtests() -> dict:
        return service.backtests()

    @app.get("/api/paper")
    def paper_portfolio() -> dict:
        return service.paper_portfolio()

    @app.patch("/api/paper/config")
    def configure_paper(payload: PaperConfigUpdate) -> dict:
        return service.configure_paper_portfolio(enabled=payload.enabled)

    @app.get("/api/system/status")
    def status() -> dict:
        return service.system_status()

    @app.post("/api/system/refresh")
    def refresh() -> dict:
        return service.refresh_market()

    resolved_static = Path(static_dir) if static_dir else Path(__file__).with_name("static")
    if resolved_static.is_dir():
        assets = resolved_static / "assets"
        if assets.is_dir():
            app.mount("/assets", StaticFiles(directory=assets), name="assets")

        @app.get("/{full_path:path}", include_in_schema=False)
        def frontend(full_path: str) -> FileResponse:
            requested = resolved_static / full_path
            if full_path and requested.is_file() and resolved_static in requested.resolve().parents:
                return FileResponse(requested)
            return FileResponse(resolved_static / "index.html")

    return app


async def _refresh_loop(service: DashboardService) -> None:
    while True:
        await asyncio.to_thread(service.sync_downloaded_history)
        result = await asyncio.to_thread(service.refresh_market)
        delay = 15.0
        if result["status"] == "error":
            job = service.repository.get_job("market_refresh") or {}
            delay = min(15.0 * (2 ** max(int(job.get("attempts") or 1) - 1, 0)), 300.0)
        await asyncio.sleep(delay)


async def _forecast_loop(service: DashboardService) -> None:
    await asyncio.sleep(3)
    while True:
        delay = 300.0
        try:
            result = await asyncio.to_thread(service.roll_daily_forecasts)
            delay = float(result.get("retry_after_seconds") or delay)
        except Exception as exc:  # noqa: BLE001 - a scheduler iteration must not kill the loop.
            with suppress(Exception):
                service.repository.set_job(
                    "forecast_roll",
                    "error",
                    detail=f"{type(exc).__name__}: {exc}",
                )
            try:
                job = service.repository.get_job("daily_roll") or {}
                delay = float(
                    service.daily_roll_retry_seconds(int(job.get("attempts") or 1))
                )
            except Exception:  # noqa: BLE001 - retry even when job persistence is unavailable.
                delay = 300.0
        await asyncio.sleep(delay)


def _model_values(model: BaseModel, *, exclude_none: bool = False) -> dict:
    if hasattr(model, "model_dump"):
        return model.model_dump(exclude_none=exclude_none)
    return model.dict(exclude_none=exclude_none)
