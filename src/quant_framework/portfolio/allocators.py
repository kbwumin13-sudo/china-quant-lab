"""Replaceable position allocation policies."""

from __future__ import annotations

from dataclasses import dataclass
import math
from types import MappingProxyType
from typing import Any, Protocol


@dataclass(frozen=True)
class PositionContext:
    """Account and market state available when sizing an entry."""

    cash: float
    equity: float
    price: float
    volatility: float | None = None


class PositionAllocator(Protocol):
    """Contract implemented by portfolio sizing policies."""

    def allocate(self, context: PositionContext) -> int:
        """Return a non-negative whole-share order size."""


@dataclass(frozen=True)
class FixedFractionAllocator:
    """Allocate a fixed fraction of currently available cash."""

    fraction: float = 0.95

    def __post_init__(self) -> None:
        if not 0 < self.fraction <= 1:
            raise ValueError("fraction must be in (0, 1].")

    def allocate(self, context: PositionContext) -> int:
        if not _positive_finite(context.cash) or not _positive_finite(context.price):
            return 0
        return max(0, int(context.cash * self.fraction / context.price))


@dataclass(frozen=True)
class AtrRiskAllocator:
    """Size a unit so one volatility unit risks a fraction of equity."""

    risk_fraction: float = 0.01

    def __post_init__(self) -> None:
        if not 0 < self.risk_fraction <= 1:
            raise ValueError("risk_fraction must be in (0, 1].")

    def allocate(self, context: PositionContext) -> int:
        if (
            not _positive_finite(context.cash)
            or not _positive_finite(context.equity)
            or not _positive_finite(context.price)
            or not _positive_finite(context.volatility)
        ):
            return 0
        by_risk = int(context.equity * self.risk_fraction / float(context.volatility))
        by_cash = int(context.cash / context.price)
        return max(0, min(by_risk, by_cash))


ALLOCATORS = MappingProxyType(
    {
        "fixed_fraction": FixedFractionAllocator,
        "atr_risk": AtrRiskAllocator,
    }
)


def build_allocator(name: str, params: dict[str, Any] | None = None) -> PositionAllocator:
    """Build a registered allocator from configuration."""

    allocator_cls = ALLOCATORS.get(name)
    if allocator_cls is None:
        raise ValueError(f"Unsupported portfolio allocator: {name}")
    return allocator_cls(**(params or {}))


def _positive_finite(value: float | None) -> bool:
    return value is not None and math.isfinite(float(value)) and float(value) > 0
