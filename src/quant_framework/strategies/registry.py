"""Strategy registration independent of CLI and runner implementations."""

from __future__ import annotations

from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any


@dataclass(frozen=True)
class StrategyDefinition:
    name: str
    strategy_class: type
    defaults: dict[str, Any] = field(default_factory=dict)


class StrategyRegistry:
    """Mutable-at-composition-time registry with a small lookup API."""

    def __init__(self) -> None:
        self._definitions: dict[str, StrategyDefinition] = {}

    def register(
        self,
        name: str,
        strategy_class: type,
        *,
        defaults: dict[str, Any] | None = None,
    ) -> None:
        if not name:
            raise ValueError("Strategy name must not be empty.")
        if name in self._definitions:
            raise ValueError(f"Strategy already registered: {name}")
        self._definitions[name] = StrategyDefinition(
            name=name,
            strategy_class=strategy_class,
            defaults=dict(defaults or {}),
        )

    def get(self, name: str) -> StrategyDefinition | None:
        return self._definitions.get(name)

    def resolve(self, name: str) -> StrategyDefinition:
        definition = self.get(name)
        if definition is None:
            raise ValueError(f"Unsupported strategy: {name}")
        return definition

    def names(self) -> tuple[str, ...]:
        return tuple(sorted(self._definitions))

    def classes(self):  # noqa: ANN201 - compatibility mapping for existing callers.
        return MappingProxyType(
            {name: definition.strategy_class for name, definition in self._definitions.items()}
        )
