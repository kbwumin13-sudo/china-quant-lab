"""Deterministic local paper-trading execution over dashboard signals."""

from __future__ import annotations

import math
from typing import Iterable

from .models import QuoteSnapshot, SignalSnapshot
from .repository import DashboardRepository


class PaperTradingEngine:
    """Turn eligible PB+ROE signals into local simulated fills."""

    lot_size = 100

    def __init__(self, repository: DashboardRepository) -> None:
        self.repository = repository

    def process(
        self,
        quotes: Iterable[QuoteSnapshot],
        signals: Iterable[SignalSnapshot],
    ) -> int:
        account = self.repository.get_paper_account()
        if not account["enabled"]:
            return 0
        quote_by_code = {quote.code: quote for quote in quotes}
        positions = {row["code"]: row for row in self.repository.list_paper_positions()}
        equity = float(account["cash"]) + sum(
            int(position["quantity"])
            * float(quote_by_code.get(code).price or position["average_cost"])
            for code, position in positions.items()
        )
        fills = 0
        for signal in signals:
            quote = quote_by_code.get(signal.code)
            if not self._eligible_quote(quote) or signal.risk_status != "OK":
                continue
            if signal.action == "BUY" and signal.code not in positions:
                if len(positions) >= int(account["max_positions"]):
                    continue
                gross_value = equity - float(account["cash"])
                gross_capacity = max(
                    0.0,
                    equity * float(account["max_gross_fraction"]) - gross_value,
                )
                budget = min(
                    float(account["cash"]),
                    equity * float(account["max_position_fraction"]),
                    gross_capacity,
                )
                fill_price = float(quote.price) * (1 + float(account["slippage"]))
                all_in_price = fill_price * (1 + float(account["commission"]))
                quantity = math.floor(budget / all_in_price / self.lot_size) * self.lot_size
                if quantity <= 0:
                    continue
                commission = fill_price * quantity * float(account["commission"])
                side = "BUY"
            elif signal.action == "SELL" and signal.code in positions:
                quantity = int(positions[signal.code]["quantity"])
                fill_price = float(quote.price) * (1 - float(account["slippage"]))
                commission = fill_price * quantity * float(account["commission"])
                side = "SELL"
            else:
                continue
            decision_key = f"{signal.code}:{side}:{quote.quote_time or quote.received_at}"
            if self.repository.apply_paper_fill(
                decision_key=decision_key,
                code=signal.code,
                name=quote.name,
                side=side,
                quantity=quantity,
                requested_price=float(quote.price),
                fill_price=fill_price,
                commission=commission,
                reason=signal.reason,
                quote_time=quote.quote_time,
            ):
                fills += 1
                account = self.repository.get_paper_account()
                positions = {
                    row["code"]: row for row in self.repository.list_paper_positions()
                }
        return fills

    @staticmethod
    def _eligible_quote(quote: QuoteSnapshot | None) -> bool:
        return bool(
            quote
            and not quote.is_stale
            and quote.market_status == "trading"
            and quote.price is not None
            and math.isfinite(float(quote.price))
            and quote.price > 0
        )
