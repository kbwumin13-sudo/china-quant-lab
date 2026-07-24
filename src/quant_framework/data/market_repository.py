"""DuckDB query facade over the market-data Parquet lake."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

import pandas as pd

if TYPE_CHECKING:
    import duckdb


class MarketDataRepository:
    """Query security metadata and per-symbol daily Parquet with DuckDB."""

    def __init__(
        self,
        root: str | Path = "data/market",
        *,
        refresh_catalog: bool = True,
    ) -> None:
        self.root = Path(root)
        if self.root.name == "valuation_daily":
            self.daily_dir = self.root
            self.lake_root = self.root.parent
        else:
            self.daily_dir = self.root / "valuation_daily"
            self.lake_root = self.root
        self.catalog_path = self.lake_root / "market.duckdb"
        if refresh_catalog:
            self.refresh_catalog()

    def refresh_catalog(self) -> None:
        """Refresh persistent views after Parquet files are atomically replaced."""
        self.lake_root.mkdir(parents=True, exist_ok=True)
        master = self.lake_root / "security_master.parquet"
        daily_glob = self.daily_dir / "*.parquet"
        daily_files = list(self.daily_dir.glob("*.parquet"))
        with self._connect() as connection:
            if master.exists():
                connection.execute(
                    f"CREATE OR REPLACE VIEW security_master AS SELECT * FROM read_parquet({_sql_literal(master)})"
                )
            else:
                connection.execute("DROP VIEW IF EXISTS security_master")
            if daily_files:
                connection.execute(
                    f"CREATE OR REPLACE VIEW daily_history AS SELECT * FROM read_parquet({_sql_literal(daily_glob)}, union_by_name=true)"
                )
            else:
                connection.execute("DROP VIEW IF EXISTS daily_history")

    def load_security_master(self) -> pd.DataFrame:
        path = self.lake_root / "security_master.parquet"
        if not path.exists():
            raise FileNotFoundError(f"Security master does not exist: {path}")
        with self._connect() as connection:
            return connection.execute("SELECT * FROM security_master ORDER BY symbol").fetch_df()

    def list_symbols(self, limit: int | None = None) -> list[str]:
        if limit is not None and limit < 0:
            raise ValueError("limit must be non-negative")
        if not any(self.daily_dir.glob("*.parquet")):
            return []
        sql = "SELECT DISTINCT symbol FROM daily_history ORDER BY symbol"
        params: list[object] = []
        if limit is not None:
            sql += " LIMIT ?"
            params.append(limit)
        with self._connect() as connection:
            return [str(row[0]) for row in connection.execute(sql, params).fetchall()]

    def universe_as_of(self, date: str | pd.Timestamp) -> pd.DataFrame:
        path = self.lake_root / "security_master.parquet"
        if not path.exists():
            raise FileNotFoundError(f"Security master does not exist: {path}")
        as_of = pd.Timestamp(date).date()
        with self._connect() as connection:
            return connection.execute(
                """
                SELECT *
                FROM security_master
                WHERE CAST(ipo_date AS DATE) <= ?
                  AND (out_date IS NULL OR CAST(out_date AS DATE) >= ?)
                ORDER BY symbol
                """,
                [as_of, as_of],
            ).fetch_df()

    def load_daily(
        self,
        symbol: str,
        start_date: str | None = None,
        end_date: str | None = None,
    ) -> pd.DataFrame:
        path = self._daily_path(symbol)
        if not path.exists():
            raise FileNotFoundError(f"Daily history does not exist for {symbol}: {path}")
        frame = pd.read_parquet(path)
        frame["date"] = pd.to_datetime(frame["date"])
        if start_date is not None:
            frame = frame[frame["date"] >= pd.Timestamp(start_date)]
        if end_date is not None:
            frame = frame[frame["date"] <= pd.Timestamp(end_date)]
        return frame.sort_values("date").reset_index(drop=True)

    def _daily_path(self, symbol: str) -> Path:
        normalized = self._normalize_symbol(symbol)
        safe = normalized.replace("/", "_").replace("\\", "_").replace(".", "_")
        return self.daily_dir / f"{safe}.parquet"

    @staticmethod
    def _normalize_symbol(symbol: str) -> str:
        normalized = symbol.lower().strip().replace("_", ".", 1)
        if "." not in normalized and normalized.isdigit() and len(normalized) == 6:
            normalized = f"sh.{normalized}" if normalized.startswith("6") else f"sz.{normalized}"
        return normalized

    def _connect(self) -> "duckdb.DuckDBPyConnection":
        try:
            import duckdb
        except ImportError as exc:  # pragma: no cover - packaging error path
            raise RuntimeError("DuckDB is required to query the market Parquet lake") from exc
        return duckdb.connect(str(self.catalog_path))


def _sql_literal(path: Path) -> str:
    return "'" + str(path).replace("'", "''") + "'"
