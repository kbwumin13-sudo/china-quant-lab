"""Recompute portfolio and direction metrics from the published aggregates."""

import csv
from collections import defaultdict
from datetime import date
from math import isclose, isfinite
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def read(name):
    with (ROOT / f"{name}.csv").open(encoding="utf-8", newline="") as file:
        return list(csv.DictReader(file))


def portfolio_metrics(values, terminal, days):
    """Return annual growth and peak-to-trough loss, both in percent."""
    if days <= 0 or not values or not isfinite(terminal) or terminal <= 0:
        raise ValueError("Expected a positive time span and liquidation multiple")
    high, loss = 1.0, 0.0
    for value in values:
        if not isfinite(value) or value <= 0:
            raise ValueError("Invalid NAV")
        high = max(high, value)
        loss = max(loss, 1 - value / high)
    return 100 * (terminal ** (365.25 / days) - 1), 100 * loss


def direction_metrics(rows):
    """Pool decisions before computing rates. Months vary in coverage."""
    tp, tn, fp, fn = (sum(int(r[k]) for r in rows) for k in ("tp", "tn", "fp", "fn"))
    if not (tp + fn and tn + fp):
        raise ValueError("Both classes must be represented")
    n = tp + tn + fp + fn
    acc = (tp + tn) / n
    balanced = (tp / (tp + fn) + tn / (tn + fp)) / 2
    errors = [float(r["squared_error"]) for r in rows if r["squared_error"]]
    if errors and len(errors) != len(rows):
        raise ValueError("Incomplete probability scores")
    brier = sum(errors) / n if errors else None
    return tp + tn, tn, acc, balanced, brier


def main():
    nav, strategies = read("nav"), read("strategies")
    dates = [date.fromisoformat(r["date"]) for r in nav]
    if len(dates) != 2992 or dates != sorted(set(dates)):
        raise ValueError("Expected 2,992 distinct chronological sessions")
    span = (dates[-1] - dates[0]).days
    stress = {r["strategy"]: r for r in read("stress")}
    names = {r["strategy"] for r in strategies}
    if names != set(nav[0]) - {"date"} or names != set(stress):
        raise ValueError("Unmatched strategy columns")
    print(f"{dates[0]} to {dates[-1]}   |   {len(dates):,} sessions")
    print("Strategy     CAGR      Max DD    Cost x3    Day +1   From 2021")
    for row in strategies:
        name = row["strategy"]
        values = [float(r[name]) for r in nav]
        cagr, loss = portfolio_metrics(values, float(row["terminal_multiple"]), span)
        for value, column in [(cagr, "cagr_pct"), (loss, "drawdown_pct")]:
            if not isclose(value, float(row[column]), abs_tol=0.00005):
                raise ValueError(f"Check {column} for {name}")
        other = [float(stress[name][k]) for k in (
            "triple_cost_pct", "delay_one_day_pct", "restart_2021_pct")]
        print(f"{name:9} {cagr:7.2f}% {loss:9.2f}% " + " ".join(f"{v:8.2f}%" for v in other))

    samples = defaultdict(dict)
    for row in read("direction"):
        model, month = row["model"], row["month"]
        if month in samples[model] or min(int(row[k]) for k in ("tp", "tn", "fp", "fn")) < 0:
            raise ValueError(f"Invalid sample for {model} in {month}")
        samples[model][month] = row

    def coverage(group):
        return {m: (int(r["tp"]) + int(r["fn"]), int(r["tn"]) + int(r["fp"]))
                for m, r in group.items()}

    reference = coverage(samples["always_up"])
    if len(reference) != 136 or tuple(map(sum, zip(*reference.values()))) != (455, 361):
        raise ValueError("Unexpected class counts")
    print("\n20-day ETF direction   |   816 observations")
    print("Model         Hits   Non-up    Accuracy   Balanced     Brier")
    for model, group in samples.items():
        if coverage(group) != reference:
            raise ValueError(f"Different monthly coverage for {model}")
        hits, tn, acc, balanced, brier = direction_metrics(group.values())
        score = "-" if brier is None else f"{brier:.5f}"
        print(f"{model:12} {hits:5} {tn:8} {acc:10.2%} {balanced:10.2%} {score:>9}")

    print("\nConcentration vs diversification   |   Overlapping windows")
    for r in read("allocation"):
        print(f"{r['budget']:9} {r['method']:6} {r['days']}   "
              f"accuracy {float(r['accuracy']):.2%}   balanced {float(r['balanced']):.2%}")
    print("\nConvertible bonds   |   Non-overlapping cross sections")
    for r in read("bonds"):
        print(f"{r['model']:9} {r['n_periods_nonov']}   Rank IC {float(r['ic_nonov']):.4f}"
              f"   top group positive {r['top_k_win_pct']}%")


    print("\nETF ranking   |   Non-overlapping cross sections")
    for row in read("etf_ranking"):
        print(f"{row['model']:14} Rank IC {row['ic_nonov']:>7}   crash AUC {row['crash_auc']}")

    print("\nSensitivity checks   |   Historical summaries")
    for name, growth, loss, reference in (
        ("etf_variants", "from_2014_cagr_pct", "from_2014_drawdown_pct", "OFF_F1_100K_Exact"),
        ("fusion", "mean_cagr_pct", "mean_drawdown_pct", "F_V4_U1_Frozen_c50"),
    ):
        rows = read(name)
        baseline = next(r for r in rows if r["variant"] == reference)
        highest = max(rows, key=lambda r: float(r[growth]))
        print(f"{name} ({len(rows)} variants)")
        for entry in (baseline, highest):
            print(f"  {entry['variant']:33} CAGR {float(entry[growth]):.2f}%"
                  f"   max DD {float(entry[loss]):.2f}%")


if __name__ == "__main__":
    main()
