import csv
import subprocess
import sys
from pathlib import Path

import pytest

from research.evaluate import direction_metrics, portfolio_metrics

ROOT = Path(__file__).resolve().parents[1]


def test_drawdown_includes_initial_capital_and_growth_uses_settlement():
    growth, drawdown = portfolio_metrics([0.8, 1.2, 1.1], 1.05, 1461)
    assert growth == pytest.approx(100 * (1.05**0.25 - 1))
    assert drawdown == pytest.approx(20)


def test_unequal_months_use_pooled_counts():
    rows = [dict(tp=1, tn=0, fp=0, fn=0, squared_error="0.1"),
            dict(tp=0, tn=1, fp=2, fn=1, squared_error="0.9")]
    assert direction_metrics(rows) == pytest.approx((2, 1, 2/5, 5/12, 0.2))


def test_published_snapshot(tmp_path):
    script = ROOT / "research" / "evaluate.py"
    report = subprocess.check_output([sys.executable, str(script)], cwd=tmp_path, text=True)
    assert "2,992 sessions" in report and "0.1380" in report
    with (script.parent / "direction.csv").open() as file:
        data = list(csv.DictReader(file))
    for name, hits, nonrise in [("masked", 452, 74), ("trend220", 464, 136)]:
        assert direction_metrics([r for r in data if r["model"] == name])[:2] == (hits, nonrise)
