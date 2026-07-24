"""CLI for data download and backtest execution."""

from __future__ import annotations

import argparse
from dataclasses import replace
import json
from pathlib import Path

import pandas as pd

from quant_framework.analysis.stats_validator import validate_trade_returns
from quant_framework.backtest import BacktestRunner
from quant_framework.config import BacktestConfig, StrategyConfig, load_backtest_config
from quant_framework.data import AkshareDataProvider, ParquetStore
from quant_framework.strategies import STRATEGY_REGISTRY


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="quant-framework")
    subparsers = parser.add_subparsers(dest="command", required=True)

    download = subparsers.add_parser("download", help="Download A-share daily data.")
    download.add_argument("--symbol", required=True)
    download.add_argument("--start-date", required=True)
    download.add_argument("--end-date", required=True)
    download.add_argument("--data-dir", default="data/raw/daily")

    backtest = subparsers.add_parser("backtest", help="Run a single-symbol daily backtest.")
    backtest.add_argument("--config", help="Load strategy, portfolio and execution settings from YAML.")
    backtest.add_argument("--symbol")
    backtest.add_argument("--start-date")
    backtest.add_argument("--end-date")
    backtest.add_argument("--data-dir", default="data/market")
    backtest.add_argument("--strategy", choices=STRATEGY_REGISTRY.names(), default="ma_cross")
    backtest.add_argument("--cash", type=float, default=100_000)
    backtest.add_argument("--commission", type=float, default=0.0003)
    backtest.add_argument("--slippage", type=float, default=0.0001)
    backtest.add_argument("--short-window", type=int, default=20)
    backtest.add_argument("--long-window", type=int, default=60)
    backtest.add_argument("--position-size", type=float, default=0.95)
    backtest.add_argument("--window-size", type=int, default=5)
    backtest.add_argument("--k1", type=float, default=0.2)
    backtest.add_argument("--k2", type=float, default=0.5)
    backtest.add_argument("--boll-period", type=int, default=20)
    backtest.add_argument("--boll-devfactor", type=float, default=2.0)
    backtest.add_argument("--entry-window", type=int, default=20)
    backtest.add_argument("--exit-window", type=int, default=10)
    backtest.add_argument("--atr-window", type=int, default=20)
    backtest.add_argument("--risk-fraction", type=float, default=0.01)
    backtest.add_argument("--max-units", type=int, default=4)
    backtest.add_argument("--stats-resamples", type=int, default=1000)
    backtest.add_argument("--output-dir", default="outputs")

    dashboard = subparsers.add_parser("dashboard", help="Run the local A-share signal dashboard.")
    dashboard.add_argument("--host", default="127.0.0.1")
    dashboard.add_argument("--port", type=int, default=8000)
    dashboard.add_argument("--database", default="data/dashboard/dashboard.sqlite3")
    dashboard.add_argument("--history-dir", default="data/market/valuation_daily")
    dashboard.add_argument("--outputs-dir", default="outputs")
    dashboard.add_argument("--static-dir", default="web/dist")
    dashboard.add_argument("--no-auto-refresh", action="store_true")

    acquire = subparsers.add_parser(
        "acquire",
        help="Acquire full-market A-share history into Parquet with SQLite checkpoints and DuckDB queries.",
    )
    acquire.add_argument("--start-date", default="2015-01-01")
    acquire.add_argument("--end-date", default="auto")
    acquire.add_argument("--universe", choices=("all-a",), default="all-a")
    acquire.add_argument("--pilot-size", type=int, default=20)
    acquire.add_argument("--workers", type=int, default=2)
    acquire.add_argument(
        "--request-delay",
        type=float,
        default=0.2,
        help="Minimum delay in seconds between Baostock requests per worker.",
    )
    acquire.add_argument("--resume", action="store_true")
    acquire.add_argument(
        "--symbol",
        dest="symbols",
        action="append",
        default=[],
        help="Acquire only this Baostock symbol; repeat for multiple symbols.",
    )
    acquire.add_argument(
        "--retry-failed",
        action="store_true",
        help="Retry only tasks recorded as failed in the SQLite checkpoint.",
    )
    acquire.add_argument(
        "--data-dir",
        default="data/market",
        help="Root for per-symbol Parquet, SQLite checkpoints, and the DuckDB query catalog.",
    )
    acquire.add_argument("--output-dir", default="outputs/data_acquisition")

    acquire_status = subparsers.add_parser(
        "acquire-status",
        help="Show a live terminal dashboard for the acquisition checkpoint.",
    )
    acquire_status.add_argument("--data-dir", default="data/market")
    acquire_status.add_argument("--interval", type=float, default=2.0)
    acquire_status.add_argument("--once", action="store_true", help="Print one snapshot and exit.")

    forecast = subparsers.add_parser(
        "forecast",
        help="Generate cached daily Kronos forecasts and research recommendations.",
    )
    forecast.add_argument("--symbol", dest="symbols", action="append", default=[])
    forecast.add_argument("--limit", type=int, default=20)
    forecast.add_argument("--horizon", type=int, default=5)
    forecast.add_argument("--lookback", type=int, default=256)
    forecast.add_argument("--as-of")
    forecast.add_argument("--force", action="store_true")
    forecast.add_argument("--engine", choices=("auto", "kronos", "baseline"), default="auto")
    forecast.add_argument("--database", default="data/dashboard/dashboard.sqlite3")
    forecast.add_argument("--data-dir", default="data/market")

    daily_roll = subparsers.add_parser(
        "daily-roll",
        help="Refresh selected daily history, then roll forecasts and recommendations forward.",
    )
    daily_roll.add_argument("--symbol", dest="symbols", action="append", default=[])
    daily_roll.add_argument("--limit", type=int, default=20)
    daily_roll.add_argument("--horizon", type=int, default=5)
    daily_roll.add_argument("--lookback", type=int, default=256)
    daily_roll.add_argument("--workers", type=int, default=1)
    daily_roll.add_argument("--skip-data-update", action="store_true")
    daily_roll.add_argument("--engine", choices=("auto", "kronos", "baseline"), default="auto")
    daily_roll.add_argument("--database", default="data/dashboard/dashboard.sqlite3")
    daily_roll.add_argument("--data-dir", default="data/market")
    daily_roll.add_argument("--output-dir", default="outputs/data_acquisition")

    args = parser.parse_args(argv)
    if args.command == "backtest" and not args.config:
        missing = [name for name in ("symbol", "start_date", "end_date") if not getattr(args, name)]
        if missing:
            parser.error(
                "backtest requires --config or "
                + ", ".join(f"--{name.replace('_', '-')}" for name in missing)
            )
    if args.command == "download":
        return _download(args)
    if args.command == "backtest":
        return _backtest(args)
    if args.command == "dashboard":
        return _dashboard(args)
    if args.command == "acquire":
        return _acquire(args)
    if args.command == "acquire-status":
        return _acquire_status(args)
    if args.command == "forecast":
        return _forecast(args)
    if args.command == "daily-roll":
        return _daily_roll(args)
    raise ValueError(f"Unknown command: {args.command}")


def _download(args: argparse.Namespace) -> int:
    provider = AkshareDataProvider()
    store = ParquetStore(args.data_dir)
    df = provider.fetch_daily(args.symbol, args.start_date, args.end_date)
    path = store.save_daily(args.symbol, df)
    print(f"Saved {len(df)} rows to {path}")
    return 0


def _backtest(args: argparse.Namespace) -> int:
    config = (
        load_backtest_config(args.config)
        if args.config
        else BacktestConfig(
            symbol=args.symbol,
            start_date=args.start_date,
            end_date=args.end_date,
            cash=args.cash,
            commission=args.commission,
            slippage=args.slippage,
            data_dir=Path(args.data_dir),
            strategy=StrategyConfig(name=args.strategy, params=_strategy_params(args)),
        )
    )
    result = BacktestRunner().run(config)
    output_dir = Path(args.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    result.equity_curve.to_csv(output_dir / f"{config.symbol}_equity.csv", index=False)
    result.trades.to_csv(output_dir / f"{config.symbol}_trades.csv", index=False)
    pd.Series(result.metrics).to_csv(output_dir / f"{config.symbol}_metrics.csv", header=["value"])
    if len(result.trades) >= 2 and "return_pct" in result.trades.columns:
        validation = validate_trade_returns(result.trades, n_resamples=args.stats_resamples)
        pd.Series(
            {
                "t_statistic": validation.t_test.statistic,
                "t_p_value": validation.t_test.p_value,
                "t_mean_return": validation.t_test.mean_return,
                "t_sample_size": validation.t_test.sample_size,
                "t_significant": validation.t_test.significant,
                "bootstrap_mean_return": validation.bootstrap.mean_return,
                "bootstrap_lower_bound": validation.bootstrap.lower_bound,
                "bootstrap_upper_bound": validation.bootstrap.upper_bound,
                "bootstrap_confidence_level": validation.bootstrap.confidence_level,
                "bootstrap_n_resamples": validation.bootstrap.n_resamples,
            }
        ).to_csv(output_dir / f"{config.symbol}_stats_validation.csv", header=["value"])

    print("Backtest metrics:")
    for key, value in result.metrics.items():
        print(f"  {key}: {value:.6f}")
    return 0


def _strategy_params(args: argparse.Namespace) -> dict[str, float | int]:
    if args.strategy == "ma_cross":
        return {
            "short_window": args.short_window,
            "long_window": args.long_window,
            "position_size": args.position_size,
        }
    if args.strategy == "dual_thrust":
        return {
            "window_size": args.window_size,
            "k1": args.k1,
            "k2": args.k2,
            "position_size": args.position_size,
        }
    if args.strategy == "boll_breakout":
        return {
            "period": args.boll_period,
            "devfactor": args.boll_devfactor,
            "position_size": args.position_size,
        }
    if args.strategy == "turtle":
        return {
            "entry_window": args.entry_window,
            "exit_window": args.exit_window,
            "atr_window": args.atr_window,
            "risk_fraction": args.risk_fraction,
            "max_units": args.max_units,
        }
    raise ValueError(f"Unsupported strategy: {args.strategy}")


def _dashboard(args: argparse.Namespace) -> int:
    import uvicorn

    from quant_framework.dashboard import create_app

    static_dir = Path(args.static_dir)
    app = create_app(
        database_path=args.database,
        history_dir=args.history_dir,
        outputs_dir=args.outputs_dir,
        static_dir=static_dir if static_dir.is_dir() else None,
        auto_refresh=not args.no_auto_refresh,
    )
    uvicorn.run(app, host=args.host, port=args.port)
    return 0


def _acquire(args: argparse.Namespace) -> int:
    from quant_framework.data.acquisition import AcquisitionConfig, run_acquisition

    config = AcquisitionConfig(
        start_date=args.start_date,
        end_date=args.end_date,
        universe=args.universe,
        pilot_size=args.pilot_size,
        workers=args.workers,
        request_delay=args.request_delay,
        resume=args.resume,
        symbols=tuple(args.symbols),
        retry_failed=args.retry_failed,
        data_dir=Path(args.data_dir),
        output_dir=Path(args.output_dir),
    )
    result = run_acquisition(config)
    if result is None:
        return 0
    if isinstance(result, int):
        return result
    return int(getattr(result, "exit_code", result))


def _acquire_status(args: argparse.Namespace) -> int:
    from quant_framework.data.acquisition_status import read_snapshot, render_snapshot, watch

    if args.once:
        print(render_snapshot(read_snapshot(args.data_dir), color=False))
    else:
        watch(args.data_dir, interval=args.interval)
    return 0


def _forecast(args: argparse.Namespace) -> int:
    from quant_framework.dashboard.history import ValuationHistory
    from quant_framework.dashboard.repository import DashboardRepository
    from quant_framework.forecasting import DailyForecastCoordinator, build_forecast_engine

    root = Path(args.data_dir)
    coordinator = DailyForecastCoordinator(
        DashboardRepository(args.database),
        ValuationHistory(root / "valuation_daily"),
        build_forecast_engine(args.engine),
    )
    result = coordinator.refresh(
        args.symbols or None,
        limit=args.limit,
        horizon=args.horizon,
        lookback=args.lookback,
        force=args.force,
        as_of=args.as_of,
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return _forecast_exit_code(result)


def _daily_roll(args: argparse.Namespace) -> int:
    from quant_framework.dashboard.history import ValuationHistory
    from quant_framework.dashboard.repository import DashboardRepository
    from quant_framework.forecasting import DailyForecastCoordinator, build_forecast_engine

    root = Path(args.data_dir)
    repository = DashboardRepository(args.database)
    history = ValuationHistory(root / "valuation_daily")
    coordinator = DailyForecastCoordinator(
        repository,
        history,
        build_forecast_engine(args.engine),
    )
    selected = coordinator.select_codes(args.symbols or None, limit=args.limit)
    acquisition_exit = 0
    data_update: dict = {"status": "skipped", "detail": "--skip-data-update"}
    if not args.skip_data_update:
        from quant_framework.data.daily_update import update_daily_history

        symbols = tuple(_market_symbol(code) for code in selected)
        data_update = update_daily_history(symbols, root=root)
        acquisition_exit = 0 if data_update["status"] == "ok" else 1
        daily_quotes = []
        existing_quotes = {quote.code: quote for quote in repository.list_quotes()}
        for quote in history.local_quotes(selected):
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
        repository.upsert_quotes(daily_quotes)
        held = {row["code"] for row in repository.list_positions()}
        held.update(row["code"] for row in repository.list_paper_positions())
        repository.upsert_signals(
            history.calculate_signal(quote, held=quote.code in held)
            for quote in daily_quotes
        )
    result = coordinator.refresh(
        selected,
        limit=args.limit,
        horizon=args.horizon,
        lookback=args.lookback,
        force=True,
    )
    result["data_update"] = data_update
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return max(acquisition_exit, _forecast_exit_code(result))


def _market_symbol(code: str) -> str:
    digits = "".join(character for character in str(code) if character.isdigit())[-6:].zfill(6)
    return f"sh.{digits}" if digits.startswith(("6", "9")) else f"sz.{digits}"


def _forecast_exit_code(result: dict) -> int:
    items = result.get("items") or []
    statuses = [str(item.get("forecast", {}).get("status") or "unavailable") for item in items]
    return 0 if items and result.get("status") == "ok" and all(status == "ready" for status in statuses) else 1


if __name__ == "__main__":
    raise SystemExit(main())
