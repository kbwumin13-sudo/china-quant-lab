"""SQLite persistence for dashboard state."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Iterable

from .models import PortfolioPosition, QuoteSnapshot, SignalSnapshot, utc_now_iso


class DashboardRepository:
    def __init__(self, path: str | Path = "data/dashboard/dashboard.sqlite3") -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._initialize()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path, timeout=30)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("PRAGMA foreign_keys=ON")
        return connection

    def _initialize(self) -> None:
        with self._connect() as connection:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS quotes (
                    code TEXT PRIMARY KEY,
                    payload TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS signals (
                    code TEXT PRIMARY KEY,
                    action TEXT NOT NULL,
                    payload TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS forecasts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    code TEXT NOT NULL,
                    data_as_of TEXT NOT NULL,
                    model TEXT NOT NULL,
                    model_revision TEXT NOT NULL,
                    horizon INTEGER NOT NULL CHECK(horizon > 0),
                    lookback INTEGER NOT NULL CHECK(lookback > 0),
                    input_hash TEXT NOT NULL,
                    status TEXT NOT NULL,
                    payload TEXT NOT NULL,
                    generated_at TEXT NOT NULL,
                    UNIQUE(code, data_as_of, model, model_revision, horizon, lookback)
                );
                CREATE INDEX IF NOT EXISTS idx_forecasts_latest
                    ON forecasts(code, data_as_of DESC, generated_at DESC);
                CREATE TABLE IF NOT EXISTS portfolio (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    code TEXT NOT NULL UNIQUE,
                    name TEXT NOT NULL,
                    quantity INTEGER NOT NULL CHECK(quantity > 0),
                    cost REAL NOT NULL CHECK(cost > 0),
                    buy_date TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS jobs (
                    name TEXT PRIMARY KEY,
                    status TEXT NOT NULL,
                    detail TEXT,
                    attempts INTEGER NOT NULL DEFAULT 0,
                    last_started_at TEXT,
                    last_success_at TEXT,
                    next_retry_at TEXT,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS paper_account (
                    id INTEGER PRIMARY KEY CHECK(id = 1),
                    initial_cash REAL NOT NULL CHECK(initial_cash > 0),
                    cash REAL NOT NULL CHECK(cash >= 0),
                    enabled INTEGER NOT NULL DEFAULT 1,
                    commission REAL NOT NULL CHECK(commission >= 0),
                    slippage REAL NOT NULL CHECK(slippage >= 0),
                    max_position_fraction REAL NOT NULL
                        CHECK(max_position_fraction > 0 AND max_position_fraction <= 1),
                    max_gross_fraction REAL NOT NULL DEFAULT 0.5
                        CHECK(max_gross_fraction > 0 AND max_gross_fraction <= 1),
                    max_positions INTEGER NOT NULL DEFAULT 5 CHECK(max_positions > 0),
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS paper_positions (
                    code TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    quantity INTEGER NOT NULL CHECK(quantity > 0),
                    average_cost REAL NOT NULL CHECK(average_cost > 0),
                    opened_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS paper_orders (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    decision_key TEXT NOT NULL UNIQUE,
                    code TEXT NOT NULL,
                    name TEXT NOT NULL,
                    side TEXT NOT NULL CHECK(side IN ('BUY','SELL')),
                    quantity INTEGER NOT NULL CHECK(quantity > 0),
                    requested_price REAL NOT NULL CHECK(requested_price > 0),
                    fill_price REAL NOT NULL CHECK(fill_price > 0),
                    commission REAL NOT NULL CHECK(commission >= 0),
                    realized_pnl REAL,
                    reason TEXT NOT NULL,
                    quote_time TEXT,
                    created_at TEXT NOT NULL
                );
                """
            )
            account_columns = {
                str(row[1])
                for row in connection.execute("PRAGMA table_info(paper_account)")
            }
            if "max_gross_fraction" not in account_columns:
                connection.execute(
                    "ALTER TABLE paper_account ADD COLUMN max_gross_fraction REAL NOT NULL DEFAULT 0.5"
                )
            if "max_positions" not in account_columns:
                connection.execute(
                    "ALTER TABLE paper_account ADD COLUMN max_positions INTEGER NOT NULL DEFAULT 5"
                )
            connection.execute(
                """INSERT OR IGNORE INTO paper_account(
                       id,initial_cash,cash,enabled,commission,slippage,
                       max_position_fraction,max_gross_fraction,max_positions,updated_at
                   ) VALUES(1,1000000,1000000,1,0.0003,0.0001,0.1,0.5,5,CURRENT_TIMESTAMP)"""
            )

    def replace_quotes(self, quotes: Iterable[QuoteSnapshot]) -> None:
        now = utc_now_iso()
        rows = [(q.code, json.dumps(q.to_dict(), ensure_ascii=False), now) for q in quotes]
        with self._connect() as connection:
            connection.execute("DELETE FROM quotes")
            connection.executemany(
                """INSERT INTO quotes(code, payload, updated_at) VALUES (?, ?, ?)
                ON CONFLICT(code) DO UPDATE SET payload=excluded.payload, updated_at=excluded.updated_at""",
                rows,
            )

    def upsert_quotes(self, quotes: Iterable[QuoteSnapshot]) -> None:
        now = utc_now_iso()
        rows = [(q.code, json.dumps(q.to_dict(), ensure_ascii=False), now) for q in quotes]
        with self._connect() as connection:
            connection.executemany(
                """INSERT INTO quotes(code, payload, updated_at) VALUES (?, ?, ?)
                ON CONFLICT(code) DO UPDATE SET payload=excluded.payload, updated_at=excluded.updated_at""",
                rows,
            )

    def list_quotes(self) -> list[QuoteSnapshot]:
        with self._connect() as connection:
            rows = connection.execute("SELECT payload FROM quotes ORDER BY code").fetchall()
        return [QuoteSnapshot(**json.loads(row["payload"])) for row in rows]

    def get_quote(self, code: str) -> QuoteSnapshot | None:
        with self._connect() as connection:
            row = connection.execute("SELECT payload FROM quotes WHERE code=?", (code,)).fetchone()
        return QuoteSnapshot(**json.loads(row["payload"])) if row else None

    def replace_signals(self, signals: Iterable[SignalSnapshot]) -> None:
        now = utc_now_iso()
        rows = [
            (s.code, s.action, json.dumps(s.to_dict(), ensure_ascii=False), now)
            for s in signals
        ]
        with self._connect() as connection:
            connection.execute("DELETE FROM signals")
            connection.executemany(
                """INSERT INTO signals(code, action, payload, updated_at) VALUES (?, ?, ?, ?)
                ON CONFLICT(code) DO UPDATE SET action=excluded.action,
                payload=excluded.payload, updated_at=excluded.updated_at""",
                rows,
            )

    def upsert_signals(self, signals: Iterable[SignalSnapshot]) -> None:
        now = utc_now_iso()
        rows = [
            (s.code, s.action, json.dumps(s.to_dict(), ensure_ascii=False), now)
            for s in signals
        ]
        with self._connect() as connection:
            connection.executemany(
                """INSERT INTO signals(code, action, payload, updated_at) VALUES (?, ?, ?, ?)
                ON CONFLICT(code) DO UPDATE SET action=excluded.action,
                payload=excluded.payload, updated_at=excluded.updated_at""",
                rows,
            )

    def list_signals(self, action: str | None = None) -> list[SignalSnapshot]:
        sql = "SELECT payload FROM signals"
        params: tuple[str, ...] = ()
        if action:
            sql += " WHERE action=?"
            params = (action,)
        sql += " ORDER BY code"
        with self._connect() as connection:
            rows = connection.execute(sql, params).fetchall()
        return [SignalSnapshot(**json.loads(row["payload"])) for row in rows]

    def get_signal(self, code: str) -> SignalSnapshot | None:
        with self._connect() as connection:
            row = connection.execute("SELECT payload FROM signals WHERE code=?", (code,)).fetchone()
        return SignalSnapshot(**json.loads(row["payload"])) if row else None

    def upsert_forecast(self, payload: dict, input_hash: str) -> None:
        model = str(payload.get("cache_model") or payload["model"])
        revision = str(payload.get("cache_model_revision") or payload["model_revision"])
        with self._connect() as connection:
            connection.execute(
                """INSERT INTO forecasts(
                       code,data_as_of,model,model_revision,horizon,lookback,input_hash,
                       status,payload,generated_at
                   ) VALUES(?,?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(code,data_as_of,model,model_revision,horizon,lookback)
                   DO UPDATE SET input_hash=excluded.input_hash,status=excluded.status,
                       payload=excluded.payload,generated_at=excluded.generated_at""",
                (
                    payload["code"],
                    payload["data_as_of"],
                    model,
                    revision,
                    int(payload["horizon"]),
                    int(payload["lookback"]),
                    input_hash,
                    payload["status"],
                    json.dumps(payload, ensure_ascii=False, allow_nan=False),
                    payload["generated_at"],
                ),
            )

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
    ) -> dict | None:
        with self._connect() as connection:
            row = connection.execute(
                """SELECT payload FROM forecasts
                   WHERE code=? AND data_as_of=? AND model=? AND model_revision=?
                     AND horizon=? AND lookback=? AND input_hash=?""",
                (code, data_as_of, model, model_revision, horizon, lookback, input_hash),
            ).fetchone()
        return json.loads(row["payload"]) if row else None

    def latest_forecast(self, code: str, as_of: str | None = None) -> dict | None:
        sql = "SELECT payload FROM forecasts WHERE code=?"
        params: list[object] = [code]
        if as_of is not None:
            sql += " AND data_as_of<=?"
            params.append(as_of)
        sql += " ORDER BY data_as_of DESC,generated_at DESC LIMIT 1"
        with self._connect() as connection:
            row = connection.execute(sql, params).fetchone()
        return json.loads(row["payload"]) if row else None

    def list_latest_forecasts(self, as_of: str | None = None) -> list[dict]:
        sql = "SELECT code,payload FROM forecasts"
        params: list[object] = []
        if as_of is not None:
            sql += " WHERE data_as_of<=?"
            params.append(as_of)
        sql += " ORDER BY code,data_as_of DESC,generated_at DESC"
        with self._connect() as connection:
            rows = connection.execute(sql, params).fetchall()
        latest: dict[str, dict] = {}
        for row in rows:
            latest.setdefault(str(row["code"]), json.loads(row["payload"]))
        return list(latest.values())

    def list_forecast_history(self, code: str) -> list[dict]:
        with self._connect() as connection:
            rows = connection.execute(
                """SELECT payload FROM forecasts WHERE code=?
                   ORDER BY data_as_of DESC,generated_at DESC""",
                (code,),
            ).fetchall()
        return [json.loads(row["payload"]) for row in rows]

    def list_positions(self) -> list[sqlite3.Row]:
        with self._connect() as connection:
            return connection.execute("SELECT * FROM portfolio ORDER BY code").fetchall()

    def get_position(self, position_id: int) -> sqlite3.Row | None:
        with self._connect() as connection:
            return connection.execute("SELECT * FROM portfolio WHERE id=?", (position_id,)).fetchone()

    def create_position(self, *, code: str, name: str, quantity: int, cost: float, buy_date: str) -> int:
        now = utc_now_iso()
        try:
            with self._connect() as connection:
                cursor = connection.execute(
                    """INSERT INTO portfolio(code, name, quantity, cost, buy_date, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?)""",
                    (code, name, quantity, cost, buy_date, now, now),
                )
                return int(cursor.lastrowid)
        except sqlite3.IntegrityError as exc:
            raise ValueError(f"Position for {code} already exists or is invalid.") from exc

    def update_position(self, position_id: int, values: dict) -> None:
        allowed = {"code", "name", "quantity", "cost", "buy_date"}
        updates = {key: value for key, value in values.items() if key in allowed and value is not None}
        if not updates:
            return
        updates["updated_at"] = utc_now_iso()
        assignments = ", ".join(f"{key}=?" for key in updates)
        try:
            with self._connect() as connection:
                cursor = connection.execute(
                    f"UPDATE portfolio SET {assignments} WHERE id=?",  # noqa: S608 - keys are allowlisted.
                    (*updates.values(), position_id),
                )
                if cursor.rowcount == 0:
                    raise KeyError(position_id)
        except sqlite3.IntegrityError as exc:
            raise ValueError("Position values are invalid or code already exists.") from exc

    def delete_position(self, position_id: int) -> None:
        with self._connect() as connection:
            cursor = connection.execute("DELETE FROM portfolio WHERE id=?", (position_id,))
            if cursor.rowcount == 0:
                raise KeyError(position_id)

    def set_job(
        self,
        name: str,
        status: str,
        *,
        detail: str | None = None,
        attempts: int = 0,
        last_started_at: str | None = None,
        last_success_at: str | None = None,
        next_retry_at: str | None = None,
    ) -> None:
        now = utc_now_iso()
        with self._connect() as connection:
            connection.execute(
                """INSERT INTO jobs(name, status, detail, attempts, last_started_at,
                last_success_at, next_retry_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(name) DO UPDATE SET status=excluded.status, detail=excluded.detail,
                attempts=excluded.attempts, last_started_at=excluded.last_started_at,
                last_success_at=COALESCE(excluded.last_success_at, jobs.last_success_at),
                next_retry_at=excluded.next_retry_at, updated_at=excluded.updated_at""",
                (name, status, detail, attempts, last_started_at, last_success_at, next_retry_at, now),
            )

    def get_job(self, name: str) -> dict | None:
        with self._connect() as connection:
            row = connection.execute("SELECT * FROM jobs WHERE name=?", (name,)).fetchone()
        return dict(row) if row else None

    def list_jobs(self) -> list[dict]:
        with self._connect() as connection:
            return [dict(row) for row in connection.execute("SELECT * FROM jobs ORDER BY name")]

    def get_paper_account(self) -> dict:
        with self._connect() as connection:
            row = connection.execute("SELECT * FROM paper_account WHERE id=1").fetchone()
        if row is None:  # pragma: no cover - guarded by schema initialization.
            raise RuntimeError("Paper account is not initialized")
        result = dict(row)
        result["enabled"] = bool(result["enabled"])
        return result

    def configure_paper_account(self, *, enabled: bool) -> dict:
        with self._connect() as connection:
            connection.execute(
                "UPDATE paper_account SET enabled=?,updated_at=? WHERE id=1",
                (int(enabled), utc_now_iso()),
            )
        return self.get_paper_account()

    def list_paper_positions(self) -> list[dict]:
        with self._connect() as connection:
            rows = connection.execute("SELECT * FROM paper_positions ORDER BY code").fetchall()
        return [dict(row) for row in rows]

    def list_paper_orders(self, limit: int = 100) -> list[dict]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM paper_orders ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [dict(row) for row in rows]

    def apply_paper_fill(
        self,
        *,
        decision_key: str,
        code: str,
        name: str,
        side: str,
        quantity: int,
        requested_price: float,
        fill_price: float,
        commission: float,
        reason: str,
        quote_time: str | None,
    ) -> bool:
        """Atomically apply one simulated fill; return false for duplicates or invalid state."""

        now = utc_now_iso()
        with self._connect() as connection:
            if connection.execute(
                "SELECT 1 FROM paper_orders WHERE decision_key=?", (decision_key,)
            ).fetchone():
                return False
            account = connection.execute(
                "SELECT cash,enabled FROM paper_account WHERE id=1"
            ).fetchone()
            if account is None or not account["enabled"]:
                return False
            position = connection.execute(
                "SELECT * FROM paper_positions WHERE code=?", (code,)
            ).fetchone()
            realized_pnl = None
            if side == "BUY":
                total_cost = fill_price * quantity + commission
                if position is not None or total_cost > float(account["cash"]):
                    return False
                average_cost = total_cost / quantity
                connection.execute(
                    """INSERT INTO paper_positions(
                           code,name,quantity,average_cost,opened_at,updated_at
                       ) VALUES(?,?,?,?,?,?)""",
                    (code, name, quantity, average_cost, now, now),
                )
                cash = float(account["cash"]) - total_cost
            elif side == "SELL":
                if position is None or quantity != int(position["quantity"]):
                    return False
                proceeds = fill_price * quantity - commission
                realized_pnl = proceeds - float(position["average_cost"]) * quantity
                connection.execute("DELETE FROM paper_positions WHERE code=?", (code,))
                cash = float(account["cash"]) + proceeds
            else:
                raise ValueError(f"Unsupported paper order side: {side}")
            connection.execute(
                "UPDATE paper_account SET cash=?,updated_at=? WHERE id=1",
                (cash, now),
            )
            connection.execute(
                """INSERT INTO paper_orders(
                       decision_key,code,name,side,quantity,requested_price,
                       fill_price,commission,realized_pnl,reason,quote_time,created_at
                   ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    decision_key, code, name, side, quantity, requested_price,
                    fill_price, commission, realized_pnl, reason, quote_time, now,
                ),
            )
        return True
