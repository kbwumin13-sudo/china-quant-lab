from __future__ import annotations

from pathlib import Path
import sys
from types import ModuleType

import pytest

from quant_framework.cli import main as cli_module
from quant_framework.workflows import data_scanner


class _FakeConfig:
    def __init__(self, **kwargs) -> None:
        self.__dict__.update(kwargs)


def _install_fake_acquisition(monkeypatch, run_acquisition) -> None:
    module = ModuleType("quant_framework.data.acquisition")
    module.AcquisitionConfig = _FakeConfig
    module.run_acquisition = run_acquisition
    monkeypatch.setitem(sys.modules, module.__name__, module)


def test_acquire_cli_maps_defaults_to_config(monkeypatch) -> None:
    captured = {}

    def fake_run(config):
        captured["config"] = config
        return None

    _install_fake_acquisition(monkeypatch, fake_run)

    assert cli_module.main(["acquire"]) == 0
    config = captured["config"]
    assert config.start_date == "2015-01-01"
    assert config.end_date == "auto"
    assert config.universe == "all-a"
    assert config.pilot_size == 20
    assert config.workers == 2
    assert config.request_delay == 0.2
    assert config.resume is False
    assert config.symbols == ()
    assert config.retry_failed is False
    assert config.data_dir == Path("data/market")
    assert config.output_dir == Path("outputs/data_acquisition")


def test_acquire_cli_maps_resume_symbols_and_paths(monkeypatch, tmp_path: Path) -> None:
    captured = {}

    class Result:
        exit_code = 3

    def fake_run(config):
        captured["config"] = config
        return Result()

    _install_fake_acquisition(monkeypatch, fake_run)
    data_dir = tmp_path / "market"
    output_dir = tmp_path / "reports"

    exit_code = cli_module.main(
        [
            "acquire",
            "--start-date",
            "2020-01-01",
            "--end-date",
            "2024-12-31",
            "--pilot-size",
            "5",
            "--workers",
            "4",
            "--request-delay",
            "0.5",
            "--resume",
            "--retry-failed",
            "--symbol",
            "sh.600000",
            "--symbol",
            "sz.000001",
            "--data-dir",
            str(data_dir),
            "--output-dir",
            str(output_dir),
        ]
    )

    assert exit_code == 3
    config = captured["config"]
    assert config.start_date == "2020-01-01"
    assert config.end_date == "2024-12-31"
    assert config.pilot_size == 5
    assert config.workers == 4
    assert config.request_delay == 0.5
    assert config.resume is True
    assert config.retry_failed is True
    assert config.symbols == ("sh.600000", "sz.000001")
    assert config.data_dir == data_dir
    assert config.output_dir == output_dir


def test_legacy_scanner_forwards_to_acquire(monkeypatch) -> None:
    calls = []

    def fake_cli(argv):
        calls.append(argv)
        return 7

    monkeypatch.setattr("quant_framework.cli.main.main", fake_cli)

    with pytest.warns(FutureWarning, match="quant-framework acquire"):
        exit_code = data_scanner.main(["--symbol", "sh.600000", "--resume"])

    assert exit_code == 7
    assert calls == [["acquire", "--symbol", "sh.600000", "--resume"]]
