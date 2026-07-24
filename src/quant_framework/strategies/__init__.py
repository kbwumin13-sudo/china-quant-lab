"""Built-in strategy implementations."""

from quant_framework.strategies.boll_breakout import BollingerBreakoutStrategy
from quant_framework.strategies.dual_thrust import DualThrustStrategy
from quant_framework.strategies.ma_cross import MovingAverageCrossStrategy
from quant_framework.strategies.registry import StrategyDefinition, StrategyRegistry
from quant_framework.strategies.turtle import TurtleTradingStrategy

STRATEGY_REGISTRY = StrategyRegistry()
STRATEGY_REGISTRY.register(
    "ma_cross",
    MovingAverageCrossStrategy,
    defaults={"short_window": 20, "long_window": 60, "position_size": 0.95},
)
STRATEGY_REGISTRY.register(
    "dual_thrust",
    DualThrustStrategy,
    defaults={"window_size": 5, "k1": 0.2, "k2": 0.5, "position_size": 0.95},
)
STRATEGY_REGISTRY.register(
    "boll_breakout",
    BollingerBreakoutStrategy,
    defaults={"period": 20, "devfactor": 2.0, "position_size": 0.95},
)
STRATEGY_REGISTRY.register(
    "turtle",
    TurtleTradingStrategy,
    defaults={
        "entry_window": 20,
        "exit_window": 10,
        "atr_window": 20,
        "risk_fraction": 0.01,
        "max_units": 4,
    },
)

# Compatibility view for callers that previously imported the dictionary.
STRATEGIES = STRATEGY_REGISTRY.classes()

__all__ = [
    "BollingerBreakoutStrategy",
    "DualThrustStrategy",
    "MovingAverageCrossStrategy",
    "STRATEGIES",
    "STRATEGY_REGISTRY",
    "StrategyDefinition",
    "StrategyRegistry",
    "TurtleTradingStrategy",
]
