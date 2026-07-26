from __future__ import annotations

from pathlib import Path

import pytest

from quant_framework.data.acquisition import AcquisitionCheckpoint, AcquisitionConfig
from quant_framework.data.acquisition_status import read_snapshot, render_snapshot, watch


def _checkpoint(root: Path) -> None:
    config = AcquisitionConfig(
        start_date="2020-01-01",
        end_date="2020-12-31",
        data_dir=root,
        output_dir=root / "reports",
    )
    checkpoint = AcquisitionCheckpoint(root / "acquisition.sqlite3")
    run_id = checkpoint.begin(config, "2020-12-31", ["sh.600000", "sh.600009", "sz.000001"])
    checkpoint.mark_symbol(run_id, "sh.600000", "success")
    checkpoint.mark_symbol(run_id, "sh.600009", "running")
    checkpoint.mark_symbol(run_id, "sz.000001", "retry", "temporary transport error")
    checkpoint.close()
    daily = root / "valuation_daily"
    daily.mkdir()
    (daily / "sh_600000.parquet").write_bytes(b"parquet-placeholder")


def test_snapshot_reads_progress_without_mutating_checkpoint(tmp_path: Path) -> None:
    _checkpoint(tmp_path)

    snapshot = read_snapshot(tmp_path)

    assert snapshot.total == 3
    assert snapshot.completed == 1
    assert snapshot.counts == {"retry": 1, "running": 1, "success": 1}
    assert snapshot.running_symbols == ("sh.600009",)
    assert snapshot.parquet_files == 1
    assert snapshot.parquet_bytes == len(b"parquet-placeholder")


def test_render_snapshot_contains_terminal_progress_and_operational_metrics(tmp_path: Path) -> None:
    _checkpoint(tmp_path)

    rendered = render_snapshot(read_snapshot(tmp_path), color=False, width=64)

    assert "33.33%" in rendered
    assert "success      1" in rendered
    assert "running    1" in rendered
    assert "queued      1" in rendered
    assert "sh.600009" in rendered
    assert "Press Ctrl-C" in rendered


def test_watch_rejects_non_positive_interval(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="positive"):
        watch(tmp_path, interval=0)
