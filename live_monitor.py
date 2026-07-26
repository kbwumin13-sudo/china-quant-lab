"""Compatibility entry point for the packaged legacy email monitor."""

from quant_framework.workflows.live_monitor import *  # noqa: F403
from quant_framework.workflows.live_monitor import main


if __name__ == "__main__":
    raise SystemExit(main())
