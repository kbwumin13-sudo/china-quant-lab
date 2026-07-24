"""Local Parquet storage for normalized market data."""

from __future__ import annotations

import os
from pathlib import Path
import tempfile

import pandas as pd


class ParquetStore:
    """Persist daily market data as one Parquet file per symbol."""

    def __init__(self, root: str | Path = "data/raw/daily") -> None:
        self.root = Path(root)

    def save_daily(self, symbol: str, df: pd.DataFrame) -> Path:
        if df.empty:
            raise ValueError("Cannot save an empty daily dataframe.")
        if "date" not in df.columns:
            raise ValueError("Daily dataframe must contain a date column.")
        self.root.mkdir(parents=True, exist_ok=True)
        path = self._path(symbol)
        saved = df.copy()
        saved["date"] = pd.to_datetime(saved["date"]).dt.normalize()
        if path.exists():
            existing = pd.read_parquet(path)
            existing["date"] = pd.to_datetime(existing["date"]).dt.normalize()
            saved = pd.concat([existing, saved], ignore_index=True)
        saved = (
            saved.sort_values("date", kind="stable")
            .drop_duplicates("date", keep="last")
            .reset_index(drop=True)
        )

        temporary_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                dir=self.root,
                prefix=f".{path.stem}.",
                suffix=".tmp",
                delete=False,
            ) as temporary:
                temporary_path = Path(temporary.name)
            saved.to_parquet(temporary_path, index=False)
            os.replace(temporary_path, path)
        finally:
            if temporary_path is not None:
                temporary_path.unlink(missing_ok=True)
        return path

    def load_daily(
        self,
        symbol: str,
        start_date: str | None = None,
        end_date: str | None = None,
    ) -> pd.DataFrame:
        path = self._path(symbol)
        if not path.exists():
            raise FileNotFoundError(f"No cached daily data found for {symbol}: {path}")
        df = pd.read_parquet(path)
        df["date"] = pd.to_datetime(df["date"])
        if start_date:
            df = df[df["date"] >= pd.to_datetime(start_date)]
        if end_date:
            df = df[df["date"] <= pd.to_datetime(end_date)]
        return df.sort_values("date").reset_index(drop=True)

    def _path(self, symbol: str) -> Path:
        safe_symbol = symbol.replace("/", "_").replace("\\", "_")
        return self.root / f"{safe_symbol}.parquet"
