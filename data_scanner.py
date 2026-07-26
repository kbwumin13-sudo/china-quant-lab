"""Compatibility entry point for the packaged valuation data workflow."""

from quant_framework.workflows.data_scanner import *  # noqa: F403
from quant_framework.workflows.data_scanner import main


if __name__ == "__main__":
    raise SystemExit(main())
