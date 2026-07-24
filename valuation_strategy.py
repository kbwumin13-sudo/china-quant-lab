"""Compatibility entry point for the packaged PB + ROE backtest workflow."""

from quant_framework.workflows.valuation_strategy import *  # noqa: F403
from quant_framework.workflows.valuation_strategy import main


if __name__ == "__main__":
    raise SystemExit(main())
