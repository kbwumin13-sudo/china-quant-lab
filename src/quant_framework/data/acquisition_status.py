"""Read-only terminal dashboard for market-data acquisition progress."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
import shutil
import sqlite3
import sys
import time


@dataclass(frozen=True)
class AcquisitionSnapshot:
    run_id: int
    run_status: str
    start_date: str
    end_date: str
    created_at: str
    counts: dict[str, int]
    running_symbols: tuple[str, ...]
    recent_successes: int
    parquet_files: int
    parquet_bytes: int
    free_bytes: int
    sampled_at: datetime

    @property
    def total(self) -> int:
        return sum(self.counts.values())

    @property
    def completed(self) -> int:
        return sum(self.counts.get(status, 0) for status in ("success", "no_data", "permanent_failure"))

    @property
    def rate_per_minute(self) -> float:
        return self.recent_successes / 15.0


def read_snapshot(data_dir: str | Path = "data/market") -> AcquisitionSnapshot:
    root = Path(data_dir)
    database = root / "acquisition.sqlite3"
    if not database.exists():
        raise FileNotFoundError(f"Acquisition checkpoint does not exist: {database}")

    connection = sqlite3.connect(f"file:{database}?mode=ro", uri=True, timeout=5)
    connection.row_factory = sqlite3.Row
    try:
        run = connection.execute(
            "SELECT id,status,start_date,end_date,created_at FROM runs ORDER BY id DESC LIMIT 1"
        ).fetchone()
        if run is None:
            raise RuntimeError(f"No acquisition run exists in {database}")
        rows = connection.execute(
            "SELECT status,COUNT(*) AS count FROM symbol_tasks WHERE run_id=? GROUP BY status",
            (run["id"],),
        ).fetchall()
        running = connection.execute(
            "SELECT symbol FROM symbol_tasks WHERE run_id=? AND status='running' ORDER BY symbol",
            (run["id"],),
        ).fetchall()
        recent_successes = int(
            connection.execute(
                """SELECT COUNT(*) FROM symbol_tasks
                   WHERE run_id=? AND status='success'
                     AND updated_at >= datetime('now','-15 minutes')""",
                (run["id"],),
            ).fetchone()[0]
        )
    finally:
        connection.close()

    parquet_paths = list((root / "valuation_daily").glob("*.parquet"))
    return AcquisitionSnapshot(
        run_id=int(run["id"]),
        run_status=str(run["status"]),
        start_date=str(run["start_date"]),
        end_date=str(run["end_date"]),
        created_at=str(run["created_at"]),
        counts={str(row["status"]): int(row["count"]) for row in rows},
        running_symbols=tuple(str(row["symbol"]) for row in running),
        recent_successes=recent_successes,
        parquet_files=len(parquet_paths),
        parquet_bytes=sum(path.stat().st_size for path in parquet_paths),
        free_bytes=shutil.disk_usage(root).free,
        sampled_at=datetime.now(timezone.utc),
    )


def render_snapshot(snapshot: AcquisitionSnapshot, *, color: bool = True, width: int | None = None) -> str:
    width = max(48, min(width or shutil.get_terminal_size((88, 24)).columns, 110))
    bar_width = max(20, width - 24)
    ratio = snapshot.completed / snapshot.total if snapshot.total else 0.0
    filled = min(bar_width, round(bar_width * ratio))
    bar = "#" * filled + "-" * (bar_width - filled)
    rate = snapshot.rate_per_minute
    remaining = max(snapshot.total - snapshot.completed, 0)
    eta = _format_duration(remaining / rate * 60) if rate > 0 else "calculating"
    counts = snapshot.counts

    green = "\033[32m" if color else ""
    yellow = "\033[33m" if color else ""
    red = "\033[31m" if color else ""
    cyan = "\033[36m" if color else ""
    bold = "\033[1m" if color else ""
    reset = "\033[0m" if color else ""

    lines = [
        f"{bold}{cyan}A-share acquisition monitor{reset}  run #{snapshot.run_id}  status={snapshot.run_status}",
        f"range {snapshot.start_date} -> {snapshot.end_date}    refreshed {snapshot.sampled_at.astimezone().strftime('%H:%M:%S')}",
        "",
        f"[{green}{bar}{reset}] {ratio:6.2%}  {snapshot.completed:,}/{snapshot.total:,}",
        "",
        f"{green}success {counts.get('success', 0):>6,}{reset}    "
        f"{cyan}running {counts.get('running', 0):>4,}{reset}    "
        f"{yellow}queued {counts.get('pending', 0) + counts.get('retry', 0):>6,}{reset}",
        f"no data {counts.get('no_data', 0):>6,}    "
        f"{red}permanent failures {counts.get('permanent_failure', 0):>4,}{reset}",
        "",
        f"15m throughput  {rate:6.1f} symbols/min    ETA {eta}",
        f"Parquet         {snapshot.parquet_files:>6,} files    {_format_bytes(snapshot.parquet_bytes)}",
        f"disk free       {_format_bytes(snapshot.free_bytes)}",
        "",
        "active          " + (", ".join(snapshot.running_symbols) or "none"),
        "",
        "Queued includes resumable tasks recovered from interrupted worker pools.",
        _status_footer(snapshot.run_status),
    ]
    return "\n".join(lines)


def watch(data_dir: str | Path = "data/market", *, interval: float = 2.0) -> None:
    if interval <= 0:
        raise ValueError("interval must be positive")
    interactive = sys.stdout.isatty()
    if interactive:
        print("\033[?25l", end="", flush=True)
    try:
        while True:
            snapshot = read_snapshot(data_dir)
            dashboard = render_snapshot(snapshot, color=interactive)
            if interactive:
                print("\033[2J\033[H" + dashboard, end="", flush=True)
            else:
                print(dashboard, flush=True)
                return
            if snapshot.run_status in {"complete", "failed"} and not snapshot.running_symbols:
                return
            time.sleep(interval)
    except KeyboardInterrupt:
        return
    finally:
        if interactive:
            print("\033[?25h", end="\n", flush=True)


def _format_bytes(value: int) -> str:
    size = float(value)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024 or unit == "TB":
            return f"{size:.1f} {unit}"
        size /= 1024
    raise AssertionError("unreachable")


def _format_duration(seconds: float) -> str:
    total_minutes = max(round(seconds / 60), 0)
    hours, minutes = divmod(total_minutes, 60)
    return f"{hours}h {minutes:02d}m" if hours else f"{minutes}m"


def _status_footer(status: str) -> str:
    if status == "running":
        return "Press Ctrl-C to close this monitor; acquisition continues in the background."
    if status == "complete":
        return "Acquisition completed."
    return "Acquisition is stopped; run acquire --resume after resolving the provider error."
