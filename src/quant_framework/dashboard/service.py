"""Application service for market refresh, signals and portfolio views."""

from __future__ import annotations

import csv
import math
import threading
from collections.abc import Iterable
from dataclasses import replace
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from quant_framework.data.acquisition_status import read_snapshot
from quant_framework.data.daily_update import update_daily_history
from quant_framework.forecasting import DailyForecastCoordinator, ForecastEngine
from quant_framework.trading_calendar import latest_completed_trading_day

from .history import ValuationHistory
from .models import PortfolioPosition, QuoteSnapshot, SignalSnapshot, utc_now_iso
from .paper_trading import PaperTradingEngine
from .provider import MarketProvider
from .repository import DashboardRepository


STATIC_NO_DATA_RISKS = {"INSUFFICIENT_HISTORY", "STALE_HISTORY", "MISSING_FACTOR"}


class DashboardService:
    def __init__(
        self,
        repository: DashboardRepository,
        provider: MarketProvider,
        *,
        history: ValuationHistory | None = None,
        outputs_dir: str | Path = "outputs",
        forecast_engine: ForecastEngine | None = None,
    ) -> None:
        self.repository = repository
        self.provider = provider
        self.history = history or ValuationHistory()
        self.outputs_dir = Path(outputs_dir)
        self.market_data_dir = (
            self.history.root.parent
            if self.history.root.name in {"daily", "valuation_daily"}
            else self.history.root
        )
        self._history_versions: dict[str, int] = {}
        self.paper_engine = PaperTradingEngine(repository)
        self.forecast_coordinator = DailyForecastCoordinator(
            repository,
            self.history,
            forecast_engine,
        )
        self._daily_roll_lock = threading.Lock()

    def bootstrap_local_cache(self) -> int:
        existing = self.repository.list_quotes()
        if existing:
            local_names = self.history.name_map()
            enriched = [
                replace(quote, name=local_names.get(quote.code, quote.name))
                if quote.name == quote.code
                else quote
                for quote in existing
            ]
            self.repository.replace_quotes(enriched)
            self._history_versions = self.history.file_versions()
            return len(existing)
        quotes = self.history.local_quotes()
        if quotes:
            self.repository.replace_quotes(quotes)
            signals = [self.history.calculate_signal(quote, held=False) for quote in quotes]
            self.repository.replace_signals(signals)
            self.repository.set_job(
                "market_refresh",
                "degraded",
                detail="使用本地历史收盘价回退，数据不是实时行情。",
            )
        self._history_versions = self.history.file_versions()
        return len(quotes)

    def sync_downloaded_history(self) -> int:
        """Ingest only new or atomically replaced history files into dashboard state."""

        current_versions = self.history.file_versions()
        changed = sorted(
            code
            for code, version in current_versions.items()
            if self._history_versions.get(code) != version
        )
        if not changed:
            return 0

        local_quotes = self.history.local_quotes(changed)
        quotes = {quote.code: quote for quote in self.repository.list_quotes()}
        signals = {signal.code: signal for signal in self.repository.list_signals()}
        positions = {row["code"] for row in self.repository.list_positions()}
        positions.update(row["code"] for row in self.repository.list_paper_positions())
        for local_quote in local_quotes:
            existing = quotes.get(local_quote.code)
            effective_quote = existing if existing and existing.source != "local-cache" else local_quote
            quotes[local_quote.code] = effective_quote
            signals[local_quote.code] = self.history.calculate_signal(
                effective_quote,
                held=local_quote.code in positions,
            )

        self.repository.replace_quotes(quotes.values())
        self.repository.replace_signals(signals.values())
        self._history_versions = current_versions
        self.repository.set_job(
            "history_sync",
            "ok",
            detail=f"已接入 {len(local_quotes)} 只新增或更新股票",
            last_success_at=utc_now_iso(),
        )
        return len(local_quotes)

    def refresh_market(self) -> dict[str, Any]:
        previous = self.repository.get_job("market_refresh") or {}
        attempts = int(previous.get("attempts") or 0)
        started_at = utc_now_iso()
        self.repository.set_job(
            "market_refresh", "running", attempts=attempts, last_started_at=started_at
        )
        try:
            quotes = [self._expire_quote(quote) for quote in self.provider.fetch_quotes()]
            if not quotes:
                raise RuntimeError("行情源返回空快照")
            positions = {row["code"] for row in self.repository.list_positions()}
            positions.update(row["code"] for row in self.repository.list_paper_positions())
            existing_signals = {signal.code: signal for signal in self.repository.list_signals()}
            signals = [
                self._market_signal(
                    quote,
                    held=quote.code in positions,
                    existing=existing_signals.get(quote.code),
                )
                for quote in quotes
            ]
            self.repository.replace_quotes(quotes)
            self.repository.replace_signals(signals)
            paper_fills = self.paper_engine.process(quotes, signals)
            success_at = utc_now_iso()
            self.repository.set_job(
                "market_refresh",
                "ok",
                detail=f"已刷新 {len(quotes)} 只股票",
                attempts=0,
                last_started_at=started_at,
                last_success_at=success_at,
            )
            return {
                "status": "ok",
                "count": len(quotes),
                "paper_fills": paper_fills,
                "updated_at": success_at,
            }
        except Exception as exc:  # noqa: BLE001 - market failure must degrade, never crash the app.
            attempts += 1
            if not self.repository.list_quotes():
                self.bootstrap_local_cache()
            delay = min(15 * (2 ** (attempts - 1)), 300)
            next_retry = (datetime.now().astimezone() + timedelta(seconds=delay)).isoformat(timespec="seconds")
            detail = f"{type(exc).__name__}: {exc}"
            self.repository.set_job(
                "market_refresh",
                "error",
                detail=detail,
                attempts=attempts,
                last_started_at=started_at,
                next_retry_at=next_retry,
            )
            return {
                "status": "error",
                "detail": detail,
                "using_cached_data": bool(self.repository.list_quotes()),
                "next_retry_at": next_retry,
            }

    def market(
        self,
        *,
        page: int = 1,
        page_size: int = 50,
        search: str | None = None,
        sort_by: str = "change_pct",
        sort_order: str = "desc",
        industry: str | None = None,
        direction: str | None = None,
        signal: str | None = None,
        data_status: str | None = None,
    ) -> dict:
        signals = {item.code: item for item in self.repository.list_signals()}
        items = [
            self._market_item(self._expire_quote(quote), signals.get(quote.code))
            for quote in self.repository.list_quotes()
        ]
        if search:
            term = search.casefold()
            items = [item for item in items if term in item["code"].casefold() or term in item["name"].casefold()]
        if industry:
            items = [item for item in items if item.get("industry") == industry]
        if direction == "up":
            items = [item for item in items if (item.get("change_pct") or 0) > 0]
        elif direction == "down":
            items = [item for item in items if (item.get("change_pct") or 0) < 0]
        elif direction == "flat":
            items = [item for item in items if (item.get("change_pct") or 0) == 0]
        if signal:
            items = [item for item in items if item.get("signal") == signal.upper()]
        if data_status == "stale":
            items = [item for item in items if item["is_stale"]]
        elif data_status == "fresh":
            items = [item for item in items if not item["is_stale"]]

        allowed_sort = {"code", "name", "price", "change", "change_pct", "amount", "signal"}
        key = sort_by if sort_by in allowed_sort else "change_pct"
        reverse = sort_order.lower() == "desc"
        items.sort(key=lambda item: (item.get(key) is not None, item.get(key)), reverse=reverse)
        total = len(items)
        covered = sum(item.get("signal") != "NO_DATA" for item in items)
        start = (page - 1) * page_size
        return {
            "items": items[start : start + page_size],
            "total": total,
            "page": page,
            "page_size": page_size,
            "summary": self.market_summary(items),
            "coverage": covered / total if total else 0.0,
            "updated_at": self._latest_quote_time(items),
        }

    def stock_detail(self, code: str) -> dict | None:
        quote = self.repository.get_quote(code)
        if quote is None:
            return None
        quote = self._expire_quote(quote)
        signal = self._safe_signal(
            quote,
            self.repository.get_signal(code) or self.history.calculate_signal(quote, held=False),
        )
        return {
            "quote": quote.to_dict(),
            "signal": signal.to_dict(),
            "history": self.history.series_for(code),
            "recommendation": self.forecast_coordinator.recommendation_for(code),
        }

    def signals(self, action: str | None = None) -> dict:
        items = self.repository.list_signals(action.upper() if action else None)
        quotes = {quote.code: quote for quote in self.repository.list_quotes()}
        payload = []
        for signal in items:
            quote = quotes.get(signal.code)
            if quote:
                quote = self._expire_quote(quote)
                signal = self._safe_signal(quote, signal)
            item = signal.to_dict()
            item.update({"name": quote.name if quote else signal.code, "price": quote.price if quote else None})
            payload.append(item)
        return {"items": payload, "total": len(payload)}

    def recommendations(
        self,
        *,
        limit: int = 50,
        action: str | None = None,
        as_of: str | None = None,
    ) -> dict:
        return self.forecast_coordinator.recommendations(
            limit=limit,
            action=action,
            as_of=as_of,
        )

    def refresh_forecasts(
        self,
        *,
        codes: list[str] | None = None,
        limit: int = 20,
        horizon: int = 5,
        lookback: int = 256,
        force: bool = False,
        as_of: str | None = None,
    ) -> dict:
        if codes is None and as_of is None:
            required = latest_completed_trading_day().isoformat()
            current = self.forecast_coordinator.recommendations(limit=200)
            ready_codes = [
                item["code"]
                for item in current["items"]
                if item["forecast"]["status"] == "ready"
                and item["forecast"]["data_as_of"] == required
            ]
            codes = ready_codes[:limit] or self._tracked_forecast_codes(limit)
            if codes:
                limit = len(codes)
        return self.forecast_coordinator.refresh(
            codes,
            limit=limit,
            horizon=horizon,
            lookback=lookback,
            force=force,
            as_of=as_of,
        )

    def roll_daily_forecasts(
        self,
        codes: Iterable[str] | None = None,
        *,
        limit: int = 20,
        horizon: int = 5,
        lookback: int = 256,
        target_date: str | date | None = None,
    ) -> dict:
        """Advance tracked histories once per completed session, then refresh forecasts."""

        target = (
            target_date.date()
            if isinstance(target_date, datetime)
            else target_date
            if isinstance(target_date, date)
            else date.fromisoformat(target_date)
            if target_date
            else latest_completed_trading_day()
        )
        target_text = target.isoformat()
        selected = (
            self.forecast_coordinator.select_codes(codes, limit=limit)
            if codes
            else self._tracked_forecast_codes(limit)
        )
        started_at = utc_now_iso()
        if not selected:
            detail = "暂无已跟踪预测股票；请先执行一次 daily-roll 指定股票"
            self.repository.set_job(
                "daily_roll",
                "idle",
                detail=detail,
                last_started_at=started_at,
            )
            return {
                "status": "idle",
                "target_date": target_text,
                "codes": [],
                "data_update": {"status": "skipped", "detail": detail},
                "forecast": None,
            }

        with self._daily_roll_lock:
            previous = self.repository.get_job("daily_roll") or {}
            attempts = int(previous.get("attempts") or 0)
            self.repository.set_job(
                "daily_roll",
                "running",
                detail=f"检查 {len(selected)} 只股票是否需要滚动到 {target_text}",
                attempts=attempts,
                last_started_at=started_at,
            )
            try:
                history_state = {
                    code: self._history_state(code)
                    for code in selected
                }
                stale_codes = [
                    code
                    for code in selected
                    if history_state[code][0] is None
                    or history_state[code][0] < target_text
                    or history_state[code][1] is None
                    or history_state[code][1] < target_text
                ]
                if stale_codes:
                    data_update = update_daily_history(
                        stale_codes,
                        root=self.market_data_dir,
                        end_date=target,
                    )
                    completed_codes = self._completed_update_codes(
                        data_update,
                        target_text,
                    )
                    self._publish_daily_history(completed_codes)
                else:
                    completed_codes = []
                    data_update = {
                        "status": "skipped",
                        "target_date": target_text,
                        "count": 0,
                        "fresh": 0,
                        "detail": "已是最近完成交易日",
                    }

                forecast = self.refresh_forecasts(
                    codes=selected,
                    limit=len(selected),
                    horizon=horizon,
                    lookback=lookback,
                )
                data_ok = not stale_codes or (
                    data_update.get("status") == "ok"
                    and set(completed_codes) == set(stale_codes)
                )
                status = "ok" if data_ok and forecast["status"] == "ok" else "degraded"
                ready = sum(
                    item["forecast"]["status"] == "ready"
                    for item in forecast["items"]
                )
                detail = (
                    f"日线待滚动 {len(stale_codes)} 只，完整 {len(completed_codes)} 只，"
                    f"目标 {target_text}；"
                    f"Kronos 就绪 {ready}/{len(selected)} 只"
                )
                finished_at = utc_now_iso()
                failure_attempts = 0 if status == "ok" else attempts + 1
                retry_after = (
                    self.daily_roll_retry_seconds(failure_attempts)
                    if failure_attempts
                    else 300
                )
                next_retry = (
                    (
                        datetime.now().astimezone()
                        + timedelta(seconds=retry_after)
                    ).isoformat(timespec="seconds")
                    if failure_attempts
                    else None
                )
                self.repository.set_job(
                    "daily_roll",
                    status,
                    detail=detail,
                    attempts=failure_attempts,
                    last_started_at=started_at,
                    last_success_at=finished_at if status == "ok" else None,
                    next_retry_at=next_retry,
                )
                return {
                    "status": status,
                    "target_date": target_text,
                    "codes": selected,
                    "data_update": data_update,
                    "forecast": forecast,
                    "retry_after_seconds": retry_after,
                }
            except Exception as exc:
                failure_attempts = attempts + 1
                retry_after = self.daily_roll_retry_seconds(failure_attempts)
                next_retry = (
                    datetime.now().astimezone()
                    + timedelta(seconds=retry_after)
                ).isoformat(timespec="seconds")
                self.repository.set_job(
                    "daily_roll",
                    "error",
                    detail=f"{type(exc).__name__}: {exc}",
                    attempts=failure_attempts,
                    last_started_at=started_at,
                    next_retry_at=next_retry,
                )
                raise

    def _tracked_forecast_codes(self, limit: int) -> list[str]:
        payloads = sorted(
            self.repository.list_latest_forecasts(),
            key=lambda payload: str(payload.get("generated_at") or ""),
            reverse=True,
        )
        selected: list[str] = []
        for payload in payloads:
            if str(payload.get("base_status") or payload.get("status")) != "ready":
                continue
            code = "".join(
                character
                for character in str(payload.get("code") or "")
                if character.isdigit()
            )[-6:]
            if code and code not in selected:
                selected.append(code.zfill(6))
            if len(selected) >= limit:
                break
        return selected

    def _history_state(self, code: str) -> tuple[str | None, str | None]:
        rows = self.history.rows_for(code)
        price_date = None
        factor_date = None
        for row in rows:
            row_date = self._date_value(row.get("date"))
            if not row_date:
                continue
            if self._finite_number(row.get("close")):
                price_date = row_date
            if self._finite_number(row.get("pb")) and self._finite_number(row.get("roe")):
                factor_date = row_date
        return price_date, factor_date

    @classmethod
    def _completed_update_codes(cls, result: dict, target: str) -> list[str]:
        completed: list[str] = []
        for item in result.get("items") or []:
            if item.get("status") != "ok":
                continue
            if cls._date_value(item.get("end_date")) != target:
                continue
            if cls._date_value(item.get("factor_through")) != target:
                continue
            code = "".join(
                character
                for character in str(item.get("symbol") or "")
                if character.isdigit()
            )[-6:]
            if code and code.zfill(6) not in completed:
                completed.append(code.zfill(6))
        return completed

    @staticmethod
    def _date_value(value: object) -> str | None:
        if value is None:
            return None
        try:
            return date.fromisoformat(str(value)[:10]).isoformat()
        except ValueError:
            return None

    @staticmethod
    def _finite_number(value: object) -> bool:
        try:
            return math.isfinite(float(value))
        except (TypeError, ValueError):
            return False

    @staticmethod
    def daily_roll_retry_seconds(attempts: int) -> int:
        return min(300 * (2 ** max(attempts - 1, 0)), 21_600)

    def _publish_daily_history(self, codes: Iterable[str]) -> None:
        existing_quotes = {quote.code: quote for quote in self.repository.list_quotes()}
        daily_quotes = []
        for quote in self.history.local_quotes(codes):
            current = existing_quotes.get(quote.code)
            daily_quotes.append(
                replace(
                    quote,
                    name=current.name if current else quote.name,
                    source="daily-roll-qfq",
                    market_status="closed",
                    is_stale=False,
                )
            )
        if not daily_quotes:
            return
        self.repository.upsert_quotes(daily_quotes)
        held = {row["code"] for row in self.repository.list_positions()}
        held.update(row["code"] for row in self.repository.list_paper_positions())
        self.repository.upsert_signals(
            self.history.calculate_signal(quote, held=quote.code in held)
            for quote in daily_quotes
        )
        self._history_versions = self.history.file_versions()

    def forecast_history(self, code: str) -> dict:
        return self.forecast_coordinator.forecast_history(code)

    def portfolio(self) -> list[dict]:
        positions = []
        for row in self.repository.list_positions():
            quote = self.repository.get_quote(row["code"])
            current = quote.price if quote else None
            market_value = current * row["quantity"] if current is not None else None
            invested = row["cost"] * row["quantity"]
            pnl = market_value - invested if market_value is not None else None
            pnl_pct = pnl / invested * 100 if pnl is not None and invested else None
            positions.append(
                PortfolioPosition(
                    id=row["id"], code=row["code"], name=row["name"], quantity=row["quantity"],
                    cost=row["cost"], buy_date=row["buy_date"], current_price=current,
                    market_value=market_value, pnl=pnl, pnl_pct=pnl_pct,
                ).to_dict()
            )
        return positions

    def paper_portfolio(self) -> dict:
        account = self.repository.get_paper_account()
        quotes = {quote.code: quote for quote in self.repository.list_quotes()}
        positions = []
        market_value = 0.0
        unrealized_pnl = 0.0
        for row in self.repository.list_paper_positions():
            quote = quotes.get(row["code"])
            current_price = float(quote.price) if quote and quote.price else float(row["average_cost"])
            value = current_price * int(row["quantity"])
            pnl = (current_price - float(row["average_cost"])) * int(row["quantity"])
            market_value += value
            unrealized_pnl += pnl
            positions.append(
                {
                    **row,
                    "current_price": current_price,
                    "market_value": value,
                    "unrealized_pnl": pnl,
                    "unrealized_pnl_pct": (
                        current_price / float(row["average_cost"]) - 1
                    ),
                }
            )
        equity = float(account["cash"]) + market_value
        realized_pnl = sum(
            float(order["realized_pnl"] or 0)
            for order in self.repository.list_paper_orders(limit=10_000)
        )
        return {
            "account": {
                **account,
                "market_value": market_value,
                "equity": equity,
                "total_return": equity / float(account["initial_cash"]) - 1,
                "unrealized_pnl": unrealized_pnl,
                "realized_pnl": realized_pnl,
            },
            "positions": positions,
            "orders": self.repository.list_paper_orders(),
        }

    def configure_paper_portfolio(self, *, enabled: bool) -> dict:
        self.repository.configure_paper_account(enabled=enabled)
        return self.paper_portfolio()

    def create_position(self, values: dict) -> dict:
        self._validate_position(values)
        position_id = self.repository.create_position(**values)
        return next(item for item in self.portfolio() if item["id"] == position_id)

    def update_position(self, position_id: int, values: dict) -> dict:
        current = self.repository.get_position(position_id)
        if current is None:
            raise KeyError(position_id)
        merged = {key: values.get(key, current[key]) for key in ("code", "name", "quantity", "cost", "buy_date")}
        self._validate_position(merged)
        self.repository.update_position(position_id, values)
        return next(item for item in self.portfolio() if item["id"] == position_id)

    @staticmethod
    def _validate_position(values: dict) -> None:
        if int(values["quantity"]) <= 0 or int(values["quantity"]) % 100:
            raise ValueError("quantity 必须是正数且为 100 股的整数倍")
        if float(values["cost"]) <= 0:
            raise ValueError("cost 必须大于 0")
        datetime.strptime(values["buy_date"], "%Y-%m-%d")

    def backtests(self) -> dict:
        runs = []
        for metrics_path in sorted(self.outputs_dir.rglob("*metrics.csv")):
            with metrics_path.open(encoding="utf-8-sig", newline="") as handle:
                rows = list(csv.reader(handle))
            metrics = {}
            for row in rows:
                if len(row) >= 2 and row[0] and row[0] != "metric":
                    try:
                        metrics[row[0]] = float(row[1])
                    except ValueError:
                        metrics[row[0]] = row[1]
            name = metrics_path.stem.removesuffix("_metrics")
            prefix = metrics_path.with_name(name)
            relative_path = metrics_path.relative_to(self.outputs_dir)
            runs.append(
                {
                    "id": str(relative_path.with_suffix("")),
                    "name": name,
                    "updated_at": datetime.fromtimestamp(
                        metrics_path.stat().st_mtime
                    ).astimezone().isoformat(timespec="seconds"),
                    "metrics": metrics,
                    "equity": _read_csv_records(prefix.with_name(f"{name}_equity.csv")),
                    "trades": _read_csv_records(prefix.with_name(f"{name}_trades.csv")),
                    "statistics": _read_value_csv(
                        prefix.with_name(f"{name}_stats_validation.csv")
                    ),
                }
            )
        runs.sort(key=lambda run: run["updated_at"], reverse=True)
        return {
            "strategy": {"pb_period": 500, "std_multiplier": 0.8, "roe_buy": 10.0, "roe_sell": 5.0},
            "runs": runs,
        }

    def system_status(self) -> dict:
        self.sync_downloaded_history()
        quotes = self.repository.list_quotes()
        signals = self.repository.list_signals()
        covered = sum(signal.action != "NO_DATA" for signal in signals)
        status = {
            "market_count": len(quotes),
            "signal_covered": covered,
            "signal_unavailable": len(signals) - covered,
            "coverage_pct": covered / len(quotes) * 100 if quotes else 0.0,
            "stale_count": sum(self._expire_quote(quote).is_stale for quote in quotes),
            "jobs": self.repository.list_jobs(),
            "forecast": self.forecast_coordinator.recommendations(limit=200),
            "disclaimer": "仅供量化研究，不构成投资建议",
        }
        try:
            snapshot = read_snapshot(self.market_data_dir)
        except (FileNotFoundError, OSError, RuntimeError, ValueError):
            status["acquisition"] = None
        else:
            queued = snapshot.counts.get("pending", 0) + snapshot.counts.get("retry", 0)
            status["acquisition"] = {
                "run_id": snapshot.run_id,
                "status": snapshot.run_status,
                "start_date": snapshot.start_date,
                "end_date": snapshot.end_date,
                "completed": snapshot.completed,
                "total": snapshot.total,
                "progress_pct": snapshot.completed / snapshot.total * 100 if snapshot.total else 0.0,
                "success": snapshot.counts.get("success", 0),
                "running": snapshot.counts.get("running", 0),
                "queued": queued,
                "failed": snapshot.counts.get("permanent_failure", 0),
                "parquet_files": snapshot.parquet_files,
                "rate_per_minute": snapshot.rate_per_minute,
                "active_symbols": list(snapshot.running_symbols),
                "sampled_at": snapshot.sampled_at.isoformat(),
            }
        return status

    @staticmethod
    def _market_item(quote: QuoteSnapshot, signal: SignalSnapshot | None) -> dict:
        item = quote.to_dict()
        safe_signal = DashboardService._safe_signal(quote, signal) if signal else None
        item["signal"] = safe_signal.action if safe_signal else "NO_DATA"
        item["signal_reason"] = safe_signal.reason if safe_signal else "尚未计算信号"
        item["risk_status"] = safe_signal.risk_status if safe_signal else "NO_SIGNAL"
        if safe_signal:
            item.update(
                {
                    "current_pb": safe_signal.current_pb,
                    "pb_lower": safe_signal.pb_lower,
                    "pb_middle": safe_signal.pb_middle,
                    "pb_upper": safe_signal.pb_upper,
                    "distance_to_lower": safe_signal.distance_to_lower,
                    "distance_to_upper": safe_signal.distance_to_upper,
                    "roe": safe_signal.roe,
                    "history_date": safe_signal.history_date,
                }
            )
        return item

    @staticmethod
    def _safe_signal(quote: QuoteSnapshot, signal: SignalSnapshot) -> SignalSnapshot:
        if quote.is_stale and signal.action != "NO_DATA":
            return replace(
                signal,
                action="NO_DATA",
                reason="行情数据已超过 45 秒，信号已停用",
                risk_status="STALE_QUOTE",
                executable_quantity=0,
            )
        return signal

    def _market_signal(
        self,
        quote: QuoteSnapshot,
        *,
        held: bool,
        existing: SignalSnapshot | None,
    ) -> SignalSnapshot:
        if (
            existing is not None
            and existing.action == "NO_DATA"
            and existing.risk_status in STATIC_NO_DATA_RISKS
            and self._signal_matches_history(existing)
        ):
            return existing
        return self.history.calculate_signal(quote, held=held)

    def _signal_matches_history(self, signal: SignalSnapshot) -> bool:
        version = self._history_versions.get(signal.code)
        if version is None:
            return True
        try:
            calculated_at = datetime.fromisoformat(signal.calculated_at)
        except (TypeError, ValueError):
            return False
        return version <= int(calculated_at.timestamp() * 1_000_000_000)

    @staticmethod
    def _expire_quote(quote: QuoteSnapshot) -> QuoteSnapshot:
        if quote.is_stale or not quote.quote_time:
            return quote
        try:
            quoted_at = datetime.fromisoformat(quote.quote_time)
            now = datetime.now(quoted_at.tzinfo) if quoted_at.tzinfo else datetime.now()
        except ValueError:
            return replace(quote, is_stale=True)
        if quoted_at.date() < latest_completed_trading_day(now):
            return replace(quote, is_stale=True)
        if quote.market_status != "trading":
            return quote
        return replace(quote, is_stale=True) if now - quoted_at > timedelta(seconds=45) else quote

    @staticmethod
    def market_summary(items: list[dict]) -> dict:
        return {
            "total": len(items),
            "up": sum((item.get("change_pct") or 0) > 0 for item in items),
            "down": sum((item.get("change_pct") or 0) < 0 for item in items),
            "flat": sum((item.get("change_pct") or 0) == 0 for item in items),
        }

    @staticmethod
    def _latest_quote_time(items: list[dict]) -> str | None:
        values = [item.get("quote_time") for item in items if item.get("quote_time")]
        return max(values) if values else None


def _read_csv_records(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    with path.open(encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


def _read_value_csv(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    with path.open(encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.reader(handle))
    values: dict[str, Any] = {}
    for row in rows:
        if len(row) < 2 or not row[0]:
            continue
        try:
            values[row[0]] = float(row[1])
        except ValueError:
            values[row[0]] = row[1]
    return values
