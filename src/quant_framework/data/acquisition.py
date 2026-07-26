"""Resumable Baostock acquisition into a SQLite + Parquet data lake."""

from __future__ import annotations

import atexit
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor, as_completed
from contextlib import nullcontext
from dataclasses import asdict, dataclass
from datetime import datetime
import json
import math
import os
from pathlib import Path
import sqlite3
import tempfile
import threading
import time
from typing import Any, Protocol

import pandas as pd


DAILY_COLUMNS = (
    "date", "symbol", "open", "high", "low", "close", "volume", "amount",
    "trade_status", "pe_ttm", "pb", "roe", "roe_pub_date", "roe_stat_date",
)

_PROCESS_PROVIDER: Any | None = None
_PROCESS_STORE: Any | None = None
_PROCESS_CHECKPOINT: Any | None = None


class ProviderError(RuntimeError):
    def __init__(self, message: str, *, retryable: bool = True) -> None:
        super().__init__(message)
        self.retryable = retryable


class QualityError(ValueError):
    pass


class SharedRequestRateLimiter:
    """Reserve request slots across threads and worker processes via SQLite."""

    def __init__(self, path: str | Path, interval: float) -> None:
        self.path = Path(path)
        self.interval = interval
        self._lock = threading.RLock()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._connection = sqlite3.connect(self.path, timeout=30, check_same_thread=False)
        self._connection.execute("PRAGMA busy_timeout=30000")
        self._connection.execute("PRAGMA journal_mode=WAL")
        self._connection.execute(
            """CREATE TABLE IF NOT EXISTS request_rate_limit(
                   name TEXT PRIMARY KEY,
                   next_request_at REAL NOT NULL
               )"""
        )
        self._connection.commit()

    def wait(self) -> None:
        if self.interval <= 0:
            return
        with self._lock:
            self._connection.execute("BEGIN IMMEDIATE")
            try:
                row = self._connection.execute(
                    "SELECT next_request_at FROM request_rate_limit WHERE name='baostock'"
                ).fetchone()
                now = time.time()
                slot = max(now, float(row[0]) if row else now)
                self._connection.execute(
                    """INSERT INTO request_rate_limit(name,next_request_at) VALUES('baostock',?)
                       ON CONFLICT(name) DO UPDATE SET next_request_at=excluded.next_request_at""",
                    (slot + self.interval,),
                )
                self._connection.commit()
            except BaseException:
                self._connection.rollback()
                raise
        delay = slot - now
        if delay > 0:
            time.sleep(delay)

    def close(self) -> None:
        self._connection.close()


class AcquisitionProvider(Protocol):
    def fetch_security_master(self) -> pd.DataFrame: ...
    def fetch_daily(self, symbol: str, start_date: str, end_date: str) -> pd.DataFrame: ...
    def fetch_profit_quarter(self, symbol: str, year: int, quarter: int) -> pd.DataFrame: ...
    def latest_trading_date(self) -> str: ...


@dataclass(frozen=True)
class AcquisitionConfig:
    start_date: str = "2015-01-01"
    end_date: str = "auto"
    universe: str = "all-a"
    pilot_size: int = 20
    workers: int = 2
    resume: bool = False
    symbols: tuple[str, ...] = ()
    retry_failed: bool = False
    data_dir: Path = Path("data/market")
    output_dir: Path = Path("outputs/data_acquisition")
    max_retries: int = 3
    retry_backoff: float = 1.0
    request_delay: float = 0.2

    def __post_init__(self) -> None:
        object.__setattr__(self, "data_dir", Path(self.data_dir))
        object.__setattr__(self, "output_dir", Path(self.output_dir))
        object.__setattr__(self, "symbols", tuple(self.symbols))
        if self.universe != "all-a":
            raise ValueError("Only universe='all-a' is supported")
        if self.pilot_size < 0 or self.workers < 1 or self.max_retries < 1:
            raise ValueError("pilot_size must be >= 0; workers and max_retries must be >= 1")
        if self.request_delay < 0:
            raise ValueError("request_delay must be non-negative")
        if pd.Timestamp(self.start_date) > pd.Timestamp.today().normalize():
            raise ValueError("start_date cannot be in the future")
        if self.end_date != "auto" and pd.Timestamp(self.end_date) < pd.Timestamp(self.start_date):
            raise ValueError("end_date must not precede start_date")


@dataclass(frozen=True)
class AcquisitionResult:
    run_id: int
    exit_code: int
    end_date: str
    counts: dict[str, int]
    report_path: Path
    pilot_symbols: tuple[str, ...] = ()

    def __int__(self) -> int:
        return self.exit_code


def normalize_security_master(raw: pd.DataFrame) -> pd.DataFrame:
    renamed = raw.rename(columns={
        "code": "symbol", "code_name": "name", "ipoDate": "ipo_date",
        "outDate": "out_date",
    }).copy()
    required = {"symbol", "name", "ipo_date", "out_date", "type", "status"}
    missing = required.difference(renamed.columns)
    if missing:
        raise QualityError(f"Security master is missing columns: {sorted(missing)}")
    renamed["symbol"] = renamed["symbol"].astype(str).str.lower().str.strip()
    security_type = pd.to_numeric(renamed["type"], errors="coerce")
    code = renamed["symbol"]
    is_exchange_a = code.str.match(r"^sh\.6\d{5}$") | (
        code.str.match(r"^sz\.[023]\d{5}$")
        & ~code.str.match(r"^sz\.20[01]\d{3}$")
    )
    result = renamed.loc[(security_type == 1) & is_exchange_a, list(required)].copy()
    result["ipo_date"] = pd.to_datetime(result["ipo_date"], errors="coerce").dt.normalize()
    result["out_date"] = pd.to_datetime(result["out_date"], errors="coerce").dt.normalize()
    result = result.dropna(subset=["symbol", "ipo_date"])
    result = result.sort_values("symbol").drop_duplicates("symbol", keep="last").reset_index(drop=True)
    return result[["symbol", "name", "ipo_date", "out_date", "status", "type"]]


def universe_as_of(master: pd.DataFrame, date: str | pd.Timestamp) -> pd.DataFrame:
    as_of = pd.Timestamp(date).normalize()
    ipo = pd.to_datetime(master["ipo_date"], errors="coerce")
    out = pd.to_datetime(master["out_date"], errors="coerce")
    return master.loc[(ipo <= as_of) & (out.isna() | (out >= as_of))].sort_values("symbol").reset_index(drop=True)


def normalize_daily(raw: pd.DataFrame, symbol: str, roe: pd.DataFrame | None = None) -> pd.DataFrame:
    frame = raw.rename(columns={
        "code": "symbol", "tradestatus": "trade_status", "peTTM": "pe_ttm",
        "pbMRQ": "pb",
    }).copy()
    frame["symbol"] = symbol
    required = {"date", "open", "high", "low", "close", "volume", "amount"}
    missing = required.difference(frame.columns)
    if missing:
        raise QualityError(f"Daily data is missing columns: {sorted(missing)}")
    frame["date"] = pd.to_datetime(frame["date"], errors="coerce").dt.normalize()
    for column in ("open", "high", "low", "close", "volume", "amount", "pe_ttm", "pb"):
        if column not in frame:
            frame[column] = pd.NA
        frame[column] = pd.to_numeric(frame[column], errors="coerce")
    frame["trade_status"] = frame.get("trade_status", pd.Series("1", index=frame.index)).astype("string")
    frame = frame.dropna(subset=["date"]).sort_values("date", kind="stable").drop_duplicates("date", keep="last")
    frame[["pe_ttm", "pb"]] = frame[["pe_ttm", "pb"]].ffill()
    profit = normalize_profit(roe) if roe is not None else _empty_profit()
    if profit.empty:
        frame["roe"] = pd.NA
        frame["roe_pub_date"] = pd.NaT
        frame["roe_stat_date"] = pd.NaT
    else:
        profit["roe_pub_date"] = profit["roe_pub_date"].astype(frame["date"].dtype)
        profit["roe_stat_date"] = profit["roe_stat_date"].astype(frame["date"].dtype)
        frame = pd.merge_asof(
            frame.sort_values("date"), profit, left_on="date", right_on="roe_pub_date",
            direction="backward", allow_exact_matches=True,
        )
    for column in DAILY_COLUMNS:
        if column not in frame:
            frame[column] = pd.NA
    return frame[list(DAILY_COLUMNS)].reset_index(drop=True)


def normalize_profit(raw: pd.DataFrame) -> pd.DataFrame:
    if raw.empty:
        return _empty_profit()
    frame = raw.rename(columns={
        "pubDate": "roe_pub_date", "statDate": "roe_stat_date", "roeAvg": "roe",
    }).copy()
    for column in ("roe_pub_date", "roe_stat_date", "roe"):
        if column not in frame:
            frame[column] = pd.NA
    frame["roe_pub_date"] = pd.to_datetime(frame["roe_pub_date"], errors="coerce").dt.normalize()
    frame["roe_stat_date"] = pd.to_datetime(frame["roe_stat_date"], errors="coerce").dt.normalize()
    frame["roe"] = pd.to_numeric(frame["roe"], errors="coerce") * 100.0
    frame = frame.dropna(subset=["roe_pub_date", "roe"])
    return (
        frame.sort_values(["roe_pub_date", "roe_stat_date"], kind="stable")
        .drop_duplicates("roe_pub_date", keep="last")
        [["roe", "roe_pub_date", "roe_stat_date"]]
        .reset_index(drop=True)
    )


def validate_daily(
    frame: pd.DataFrame,
    *,
    symbol: str | None = None,
    ipo_date: str | pd.Timestamp | None = None,
    out_date: str | pd.Timestamp | None = None,
) -> dict[str, Any]:
    if frame.empty:
        raise QualityError("Daily history is empty")
    if list(frame.columns) != list(DAILY_COLUMNS):
        raise QualityError(f"Daily schema must be exactly {list(DAILY_COLUMNS)}")
    dates = pd.to_datetime(frame["date"], errors="coerce")
    if dates.isna().any() or not dates.is_monotonic_increasing or dates.duplicated().any():
        raise QualityError("Dates must be non-null, unique, and increasing")
    if symbol is not None and not frame["symbol"].eq(symbol).all():
        raise QualityError(f"History contains a symbol other than {symbol}")
    numeric = frame[["open", "high", "low", "close", "volume", "amount", "pe_ttm", "pb", "roe"]]
    if numeric.apply(lambda column: column.map(lambda value: math.isinf(value) if pd.notna(value) else False)).any().any():
        raise QualityError("Numeric columns contain infinity")
    if (frame[["volume", "amount"]].dropna() < 0).any().any():
        raise QualityError("Volume and amount must be non-negative")
    active = frame["trade_status"].astype(str).eq("1")
    if not frame["trade_status"].astype(str).isin({"0", "1"}).all():
        raise QualityError("trade_status must contain only 0 or 1")
    prices = frame.loc[active, ["open", "high", "low", "close"]]
    if prices.isna().any().any():
        raise QualityError("Trading rows must contain complete OHLC values")
    if ((prices["high"] < prices[["open", "low", "close"]].max(axis=1)) |
            (prices["low"] > prices[["open", "high", "close"]].min(axis=1))).any():
        raise QualityError("OHLC price relationships are invalid")
    if ipo_date is not None and dates.min() < pd.Timestamp(ipo_date):
        raise QualityError("History starts before the IPO date")
    if out_date is not None and pd.notna(out_date) and dates.max() > pd.Timestamp(out_date):
        raise QualityError("History extends beyond the delisting date")
    roe_rows = frame.dropna(subset=["roe"])
    if (roe_rows["roe_pub_date"] > roe_rows["date"]).any():
        raise QualityError("ROE is visible before its publication date")
    return {
        "rows": len(frame), "start_date": dates.min().date().isoformat(),
        "end_date": dates.max().date().isoformat(),
        "suspended_rows": int((~active).sum()),
    }


def select_pilot(master: pd.DataFrame, size: int) -> list[str]:
    if size <= 0 or master.empty:
        return []
    ordered = master.sort_values("symbol")
    now = pd.Timestamp.today().normalize()
    categories = [
        ordered[pd.to_datetime(ordered["ipo_date"]) <= now - pd.DateOffset(years=10)],
        ordered[pd.to_datetime(ordered["ipo_date"]) >= now - pd.DateOffset(years=3)],
        ordered[ordered["symbol"].str.startswith("sh.688")],
        ordered[ordered["symbol"].str.startswith(("sz.300", "sz.301"))],
        ordered[pd.to_datetime(ordered["out_date"], errors="coerce") >= pd.Timestamp("2015-01-01")],
    ]
    selected: list[str] = []
    for category in categories:
        for candidate in category["symbol"]:
            if candidate not in selected:
                selected.append(candidate)
                break
    for candidate in ordered["symbol"]:
        if candidate not in selected:
            selected.append(candidate)
        if len(selected) >= size:
            break
    return selected[:size]


class MarketParquetStore:
    def __init__(self, root: str | Path) -> None:
        self.root = Path(root)

    def replace_master(self, frame: pd.DataFrame) -> Path:
        return self._atomic_write(self.root / "security_master.parquet", frame)

    def replace_daily(self, symbol: str, frame: pd.DataFrame) -> Path:
        safe = symbol.lower().replace("/", "_").replace("\\", "_").replace(".", "_")
        return self._atomic_write(self.root / "valuation_daily" / f"{safe}.parquet", frame)

    @staticmethod
    def _atomic_write(path: Path, frame: pd.DataFrame) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(dir=path.parent, prefix=f".{path.stem}.", suffix=".parquet", delete=False) as handle:
                temporary = Path(handle.name)
            frame.to_parquet(temporary, index=False)
            pd.read_parquet(temporary)
            os.replace(temporary, path)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
        return path


class AcquisitionCheckpoint:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._connection = sqlite3.connect(self.path, check_same_thread=False)
        self._connection.row_factory = sqlite3.Row
        self._connection.execute("PRAGMA busy_timeout=30000")
        self._connection.execute("PRAGMA journal_mode=WAL")
        self._initialize()

    def close(self) -> None:
        self._connection.close()

    def begin(self, config: AcquisitionConfig, end_date: str, symbols: list[str]) -> int:
        payload_dict = asdict(config)
        payload_dict["data_dir"] = str(config.data_dir)
        payload_dict["output_dir"] = str(config.output_dir)
        payload = json.dumps(payload_dict, sort_keys=True)
        with self._lock, self._connection:
            row = None
            if config.resume:
                row = self._connection.execute(
                    "SELECT id FROM runs WHERE start_date=? AND end_date=? "
                    "AND status IN ('running','failed','complete') ORDER BY id DESC LIMIT 1",
                    (config.start_date, end_date),
                ).fetchone()
            if row is None:
                cursor = self._connection.execute(
                    "INSERT INTO runs(start_date,end_date,status,config_json,created_at) VALUES(?,?,'running',?,CURRENT_TIMESTAMP)",
                    (config.start_date, end_date, payload),
                )
                run_id = int(cursor.lastrowid)
            else:
                run_id = int(row["id"])
                self._connection.execute("UPDATE runs SET status='running', finished_at=NULL WHERE id=?", (run_id,))
                self._connection.execute(
                    "UPDATE symbol_tasks SET status='retry', error='Interrupted before completion' WHERE run_id=? AND status='running'",
                    (run_id,),
                )
            self._connection.executemany(
                "INSERT OR IGNORE INTO symbol_tasks(run_id,symbol,status,attempts) VALUES(?,?,'pending',0)",
                [(run_id, symbol) for symbol in symbols],
            )
        return run_id

    def eligible_symbols(self, run_id: int, retry_failed: bool) -> list[str]:
        statuses = ("pending", "retry") + (("permanent_failure",) if retry_failed else ())
        placeholders = ",".join("?" for _ in statuses)
        with self._lock:
            rows = self._connection.execute(
                f"SELECT symbol FROM symbol_tasks WHERE run_id=? AND status IN ({placeholders}) ORDER BY symbol",
                (run_id, *statuses),
            ).fetchall()
        return [str(row["symbol"]) for row in rows]

    def mark_symbol(self, run_id: int, symbol: str, status: str, error: str | None = None) -> None:
        with self._lock, self._connection:
            self._connection.execute(
                "UPDATE symbol_tasks SET status=?, attempts=attempts+CASE WHEN ?='running' THEN 1 ELSE 0 END, error=?, updated_at=CURRENT_TIMESTAMP WHERE run_id=? AND symbol=?",
                (status, status, error, run_id, symbol),
            )

    def mark_quarter(
        self,
        run_id: int,
        symbol: str,
        year: int,
        quarter: int,
        status: str,
        error: str | None = None,
        payload_json: str | None = None,
    ) -> None:
        with self._lock, self._connection:
            self._connection.execute(
                """INSERT INTO quarter_tasks(
                       run_id,symbol,year,quarter,status,attempts,error,payload_json,updated_at
                   ) VALUES(?,?,?,?,?,1,?,?,CURRENT_TIMESTAMP)
                   ON CONFLICT(run_id,symbol,year,quarter) DO UPDATE SET
                   status=excluded.status, attempts=quarter_tasks.attempts+1,
                   error=excluded.error, payload_json=excluded.payload_json,
                   updated_at=CURRENT_TIMESTAMP""",
                (run_id, symbol, year, quarter, status, error, payload_json),
            )

    def cached_quarters(self, run_id: int, symbol: str) -> dict[tuple[int, int], pd.DataFrame]:
        with self._lock:
            rows = self._connection.execute(
                """SELECT year,quarter,payload_json FROM quarter_tasks
                   WHERE run_id=? AND symbol=? AND status IN ('success','no_data')
                     AND payload_json IS NOT NULL""",
                (run_id, symbol),
            ).fetchall()
        return {
            (int(row["year"]), int(row["quarter"])): pd.DataFrame(json.loads(row["payload_json"]))
            for row in rows
        }

    def counts(self, run_id: int) -> dict[str, int]:
        with self._lock:
            rows = self._connection.execute(
                "SELECT status, COUNT(*) AS count FROM symbol_tasks WHERE run_id=? GROUP BY status", (run_id,)
            ).fetchall()
        return {str(row["status"]): int(row["count"]) for row in rows}

    def symbols_by_status(self, run_id: int) -> dict[str, list[dict[str, str | None]]]:
        with self._lock:
            rows = self._connection.execute(
                "SELECT symbol,status,error FROM symbol_tasks WHERE run_id=? ORDER BY symbol", (run_id,)
            ).fetchall()
        result: dict[str, list[dict[str, str | None]]] = {}
        for row in rows:
            result.setdefault(str(row["status"]), []).append(
                {"symbol": str(row["symbol"]), "error": row["error"]}
            )
        return result

    def finish(self, run_id: int, status: str) -> None:
        with self._lock, self._connection:
            self._connection.execute(
                "UPDATE runs SET status=?, finished_at=CURRENT_TIMESTAMP WHERE id=?", (status, run_id)
            )

    def _initialize(self) -> None:
        with self._connection:
            self._connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS runs(
                    id INTEGER PRIMARY KEY, start_date TEXT NOT NULL, end_date TEXT NOT NULL,
                    status TEXT NOT NULL, config_json TEXT NOT NULL, created_at TEXT NOT NULL,
                    finished_at TEXT
                );
                CREATE TABLE IF NOT EXISTS symbol_tasks(
                    run_id INTEGER NOT NULL, symbol TEXT NOT NULL, status TEXT NOT NULL,
                    attempts INTEGER NOT NULL DEFAULT 0, error TEXT, updated_at TEXT,
                    PRIMARY KEY(run_id,symbol), FOREIGN KEY(run_id) REFERENCES runs(id)
                );
                CREATE TABLE IF NOT EXISTS quarter_tasks(
                    run_id INTEGER NOT NULL, symbol TEXT NOT NULL, year INTEGER NOT NULL,
                    quarter INTEGER NOT NULL, status TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0,
                    error TEXT, payload_json TEXT, updated_at TEXT,
                    PRIMARY KEY(run_id,symbol,year,quarter),
                    FOREIGN KEY(run_id) REFERENCES runs(id)
                );
                """
            )
            columns = {
                str(row[1]) for row in self._connection.execute("PRAGMA table_info(quarter_tasks)")
            }
            if "payload_json" not in columns:
                self._connection.execute("ALTER TABLE quarter_tasks ADD COLUMN payload_json TEXT")


class BaostockAcquisitionProvider:
    DAILY_FIELDS = "date,code,open,high,low,close,volume,amount,tradestatus,peTTM,pbMRQ"

    def __init__(
        self,
        request_delay: float = 0.0,
        rate_limit_path: str | Path | None = None,
    ) -> None:
        self._lock = threading.RLock()
        self._request_delay = request_delay
        self._last_request = 0.0
        self._rate_limiter = (
            SharedRequestRateLimiter(rate_limit_path, request_delay)
            if rate_limit_path is not None
            else None
        )

    def __enter__(self) -> "BaostockAcquisitionProvider":
        import baostock as bs
        result = bs.login()
        self._check(result, "Baostock login")
        return self

    def __exit__(self, *_: object) -> None:
        import baostock as bs
        bs.logout()
        if self._rate_limiter is not None:
            self._rate_limiter.close()

    def fetch_security_master(self) -> pd.DataFrame:
        import baostock as bs
        with self._lock:
            self._throttle()
            return self._frame(bs.query_stock_basic(), "security master")

    def fetch_daily(self, symbol: str, start_date: str, end_date: str) -> pd.DataFrame:
        import baostock as bs
        with self._lock:
            self._throttle()
            result = bs.query_history_k_data_plus(
                symbol, self.DAILY_FIELDS, start_date=start_date, end_date=end_date,
                frequency="d", adjustflag="2",
            )
            return self._frame(result, f"daily data for {symbol}")

    def fetch_profit_quarter(self, symbol: str, year: int, quarter: int) -> pd.DataFrame:
        import baostock as bs
        with self._lock:
            self._throttle()
            return self._frame(bs.query_profit_data(code=symbol, year=year, quarter=quarter), f"profit data for {symbol}")

    def latest_trading_date(self) -> str:
        import baostock as bs
        today = pd.Timestamp.today().normalize()
        upper = today if datetime.now().hour >= 16 else today - pd.Timedelta(days=1)
        with self._lock:
            self._throttle()
            frame = self._frame(
                bs.query_trade_dates(start_date=(upper - pd.Timedelta(days=14)).date().isoformat(), end_date=upper.date().isoformat()),
                "trade calendar",
            )
        trading = frame.loc[frame["is_trading_day"].astype(str) == "1", "calendar_date"]
        if trading.empty:
            raise ProviderError("No completed trading day was returned", retryable=False)
        return str(trading.iloc[-1])

    def _throttle(self) -> None:
        if self._rate_limiter is not None:
            self._rate_limiter.wait()
            return
        elapsed = time.monotonic() - self._last_request
        delay = self._request_delay - elapsed
        if delay > 0:
            time.sleep(delay)
        self._last_request = time.monotonic()

    @staticmethod
    def _check(result: Any, operation: str) -> None:
        if str(result.error_code) != "0":
            raise ProviderError(f"{operation} failed: {result.error_code}, {result.error_msg}")

    @classmethod
    def _frame(cls, result: Any, operation: str) -> pd.DataFrame:
        cls._check(result, operation)
        rows: list[list[str]] = []
        while result.next():
            rows.append(result.get_row_data())
        return pd.DataFrame(rows, columns=result.fields)


def run_acquisition(
    config: AcquisitionConfig,
    provider: AcquisitionProvider | None = None,
) -> AcquisitionResult:
    source = provider or BaostockAcquisitionProvider(
        config.request_delay,
        config.data_dir / "acquisition.sqlite3",
    )
    context = source if hasattr(source, "__enter__") else nullcontext(source)
    store = MarketParquetStore(config.data_dir)
    checkpoint = AcquisitionCheckpoint(config.data_dir / "acquisition.sqlite3")
    try:
        with context as active:
            end_date = active.latest_trading_date() if config.end_date == "auto" else pd.Timestamp(config.end_date).date().isoformat()
            master = normalize_security_master(_retry(lambda: active.fetch_security_master(), config))
            store.replace_master(master)
            symbols = _resolve_symbols(master, config.symbols, config.start_date, end_date)
            run_id = checkpoint.begin(config, end_date, symbols)
            pilot = select_pilot(master[master["symbol"].isin(symbols)], config.pilot_size)
            eligible = set(checkpoint.eligible_symbols(run_id, config.retry_failed))
            pending_pilot = [symbol for symbol in pilot if symbol in eligible]
            _run_symbols(active, config, store, checkpoint, run_id, master, end_date, pending_pilot)
            pilot_failed = [symbol for symbol in pilot if _symbol_status(checkpoint, run_id, symbol) != "success"]
            if pilot_failed:
                checkpoint.finish(run_id, "failed")
                result = _finish_result(config, checkpoint, run_id, end_date, pilot, 1, {"pilot_failed": pilot_failed})
                _refresh_catalog(config.data_dir)
                return result
            remaining = [symbol for symbol in checkpoint.eligible_symbols(run_id, config.retry_failed) if symbol not in pilot]
            _run_symbols(active, config, store, checkpoint, run_id, master, end_date, remaining)
            counts = checkpoint.counts(run_id)
            failed = counts.get("permanent_failure", 0) + counts.get("retry", 0) + counts.get("pending", 0)
            checkpoint.finish(run_id, "complete" if failed == 0 else "failed")
            result = _finish_result(config, checkpoint, run_id, end_date, pilot, 0 if failed == 0 else 1)
            _refresh_catalog(config.data_dir)
            return result
    finally:
        checkpoint.close()


def _run_symbols(
    provider: AcquisitionProvider, config: AcquisitionConfig, store: MarketParquetStore,
    checkpoint: AcquisitionCheckpoint, run_id: int, master: pd.DataFrame,
    end_date: str, symbols: list[str],
) -> None:
    metadata = master.set_index("symbol").to_dict("index")
    if isinstance(provider, BaostockAcquisitionProvider) and config.workers > 1:
        with ProcessPoolExecutor(
            max_workers=config.workers,
            initializer=_initialize_process_worker,
            initargs=(config,),
        ) as executor:
            futures = {
                executor.submit(
                    _acquire_symbol_in_process,
                    config,
                    run_id,
                    symbol,
                    metadata[symbol],
                    end_date,
                ): symbol
                for symbol in symbols
            }
            for completed, future in enumerate(as_completed(futures), start=1):
                symbol = futures[future]
                try:
                    future.result()
                except Exception as exc:  # noqa: BLE001 - leave a resumable task after worker failure.
                    checkpoint.mark_symbol(
                        run_id,
                        symbol,
                        "retry",
                        f"Worker failure: {type(exc).__name__}: {exc}",
                    )
                _print_progress(checkpoint, run_id, completed, len(futures))
        return

    with ThreadPoolExecutor(max_workers=config.workers) as executor:
        futures = {
            executor.submit(_acquire_symbol, provider, config, store, checkpoint, run_id, symbol, metadata[symbol], end_date): symbol
            for symbol in symbols
        }
        for completed, future in enumerate(as_completed(futures), start=1):
            future.result()
            _print_progress(checkpoint, run_id, completed, len(futures))


def _print_progress(
    checkpoint: AcquisitionCheckpoint,
    run_id: int,
    completed: int,
    total: int,
) -> None:
    if completed % 25 and completed != total:
        return
    counts = checkpoint.counts(run_id)
    summary = ", ".join(f"{status}={count}" for status, count in sorted(counts.items()))
    print(f"Acquisition progress: batch={completed}/{total}; {summary}", flush=True)


def _initialize_process_worker(config: AcquisitionConfig) -> None:
    global _PROCESS_PROVIDER, _PROCESS_STORE, _PROCESS_CHECKPOINT
    # Baostock throttles bursts of anonymous logins. Spawned workers therefore
    # stagger their first attempt and retry before allowing the pool to fail.
    time.sleep((os.getpid() % max(config.workers, 1)) * 0.5)
    last_error: Exception | None = None
    for attempt in range(config.max_retries + 2):
        provider = BaostockAcquisitionProvider(
            config.request_delay,
            config.data_dir / "acquisition.sqlite3",
        )
        try:
            provider.__enter__()
            _PROCESS_PROVIDER = provider
            break
        except ProviderError as exc:
            last_error = exc
            time.sleep(min(2 ** attempt, 8))
    else:
        raise ProviderError(f"Baostock worker login exhausted retries: {last_error}")
    _PROCESS_STORE = MarketParquetStore(config.data_dir)
    _PROCESS_CHECKPOINT = AcquisitionCheckpoint(config.data_dir / "acquisition.sqlite3")
    atexit.register(_close_process_worker)


def _close_process_worker() -> None:
    global _PROCESS_PROVIDER, _PROCESS_CHECKPOINT
    if _PROCESS_CHECKPOINT is not None:
        _PROCESS_CHECKPOINT.close()
        _PROCESS_CHECKPOINT = None
    if _PROCESS_PROVIDER is not None:
        _PROCESS_PROVIDER.__exit__(None, None, None)
        _PROCESS_PROVIDER = None


def _acquire_symbol_in_process(
    config: AcquisitionConfig,
    run_id: int,
    symbol: str,
    metadata: dict[str, Any],
    end_date: str,
) -> None:
    if _PROCESS_PROVIDER is None or _PROCESS_STORE is None or _PROCESS_CHECKPOINT is None:
        raise RuntimeError("Acquisition worker was not initialized")
    _acquire_symbol(
        _PROCESS_PROVIDER,
        config,
        _PROCESS_STORE,
        _PROCESS_CHECKPOINT,
        run_id,
        symbol,
        metadata,
        end_date,
    )


def _acquire_symbol(
    provider: AcquisitionProvider, config: AcquisitionConfig, store: MarketParquetStore,
    checkpoint: AcquisitionCheckpoint, run_id: int, symbol: str,
    metadata: dict[str, Any], end_date: str,
) -> None:
    checkpoint.mark_symbol(run_id, symbol, "running")
    try:
        daily = _retry(lambda: provider.fetch_daily(symbol, config.start_date, end_date), config)
        if daily.empty:
            checkpoint.mark_symbol(run_id, symbol, "no_data")
            return
        profit_frames: list[pd.DataFrame] = []
        cached_quarters = checkpoint.cached_quarters(run_id, symbol)
        for year, quarter in _profit_quarters(config.start_date, end_date, metadata):
            cached = cached_quarters.get((year, quarter))
            if cached is not None:
                profit_frames.append(cached)
                continue
            try:
                frame = _retry(lambda y=year, q=quarter: provider.fetch_profit_quarter(symbol, y, q), config)
                profit_frames.append(frame)
                checkpoint.mark_quarter(
                    run_id,
                    symbol,
                    year,
                    quarter,
                    "success" if not frame.empty else "no_data",
                    payload_json=json.dumps(frame.to_dict("records"), ensure_ascii=True),
                )
            except Exception as exc:  # noqa: BLE001 - quarter state is preserved before symbol classification
                checkpoint.mark_quarter(run_id, symbol, year, quarter, "permanent_failure", str(exc))
                raise
        profit = pd.concat(profit_frames, ignore_index=True) if profit_frames else pd.DataFrame()
        normalized = normalize_daily(daily, symbol, profit)
        normalized = normalized.loc[
            pd.to_datetime(normalized["date"]).between(config.start_date, end_date)
        ].reset_index(drop=True)
        if normalized.empty:
            checkpoint.mark_symbol(run_id, symbol, "no_data")
            return
        validate_daily(normalized, symbol=symbol, ipo_date=metadata["ipo_date"], out_date=metadata["out_date"])
        store.replace_daily(symbol, normalized)
        checkpoint.mark_symbol(run_id, symbol, "success")
    except Exception as exc:  # noqa: BLE001 - one symbol must not terminate the batch
        retryable = isinstance(exc, ProviderError) and exc.retryable
        checkpoint.mark_symbol(run_id, symbol, "retry" if retryable else "permanent_failure", f"{type(exc).__name__}: {exc}")


def _retry(operation: Any, config: AcquisitionConfig) -> Any:
    for attempt in range(config.max_retries):
        try:
            return operation()
        except ProviderError as exc:
            if not exc.retryable or attempt + 1 >= config.max_retries:
                raise
            time.sleep(config.retry_backoff * (2 ** attempt))
    raise AssertionError("unreachable")


def _resolve_symbols(
    master: pd.DataFrame, requested: tuple[str, ...], start_date: str, end_date: str,
) -> list[str]:
    start = pd.Timestamp(start_date)
    end = pd.Timestamp(end_date)
    ipo = pd.to_datetime(master["ipo_date"], errors="coerce")
    out = pd.to_datetime(master["out_date"], errors="coerce")
    overlapping = master.loc[(ipo <= end) & (out.isna() | (out >= start))]
    available = set(overlapping["symbol"])
    if not requested:
        return sorted(available)
    normalized = [symbol.lower().strip() for symbol in requested]
    missing = sorted(set(normalized).difference(available))
    if missing:
        raise ValueError(f"Requested symbols are absent from the A-share master: {missing}")
    return sorted(set(normalized))


def _profit_quarters(
    start_date: str, end_date: str, metadata: dict[str, Any],
) -> list[tuple[int, int]]:
    ipo = pd.Timestamp(metadata["ipo_date"])
    out = pd.Timestamp(metadata["out_date"]) if pd.notna(metadata["out_date"]) else pd.Timestamp(end_date)
    first = max(ipo, pd.Timestamp(start_date) - pd.DateOffset(years=1))
    last = min(out, pd.Timestamp(end_date))
    quarters: list[tuple[int, int]] = []
    for year in range(first.year, last.year + 1):
        for quarter, month in enumerate((3, 6, 9, 12), start=1):
            quarter_end = pd.Timestamp(year=year, month=month, day=1) + pd.offsets.MonthEnd(0)
            if first <= quarter_end <= last:
                quarters.append((year, quarter))
    return quarters


def _symbol_status(checkpoint: AcquisitionCheckpoint, run_id: int, symbol: str) -> str:
    with checkpoint._lock:
        row = checkpoint._connection.execute(
            "SELECT status FROM symbol_tasks WHERE run_id=? AND symbol=?", (run_id, symbol)
        ).fetchone()
    return str(row["status"])


def _finish_result(
    config: AcquisitionConfig, checkpoint: AcquisitionCheckpoint, run_id: int,
    end_date: str, pilot: list[str], exit_code: int, extra: dict[str, Any] | None = None,
) -> AcquisitionResult:
    counts = checkpoint.counts(run_id)
    report = {
        "run_id": run_id, "start_date": config.start_date, "end_date": end_date,
        "universe": config.universe, "north_exchange_covered": False,
        "pilot_symbols": pilot, "counts": counts,
        "classifications": checkpoint.symbols_by_status(run_id), **(extra or {}),
    }
    config.output_dir.mkdir(parents=True, exist_ok=True)
    path = config.output_dir / f"run_{run_id}.json"
    temporary = path.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(temporary, path)
    return AcquisitionResult(run_id, exit_code, end_date, counts, path, tuple(pilot))


def _empty_profit() -> pd.DataFrame:
    return pd.DataFrame({
        "roe": pd.Series(dtype="float64"),
        "roe_pub_date": pd.Series(dtype="datetime64[ns]"),
        "roe_stat_date": pd.Series(dtype="datetime64[ns]"),
    })


def _refresh_catalog(data_dir: Path) -> None:
    from quant_framework.data.market_repository import MarketDataRepository
    MarketDataRepository(data_dir)
