"""Pure PB + ROE signal calculation and execution risk helpers."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta, timezone
import math
from statistics import fmean, pstdev
from typing import Iterable

from quant_framework.domain.models import MarketStatus, QuoteSnapshot, SignalAction, SignalSnapshot


@dataclass(frozen=True)
class SignalParameters:
    pb_window: int = 500
    std_dev_multiplier: float = 0.8
    roe_buy_threshold: float = 10.0
    roe_sell_threshold: float = 5.0

    def __post_init__(self) -> None:
        if self.pb_window <= 1:
            raise ValueError("pb_window must be greater than one.")
        if self.std_dev_multiplier <= 0:
            raise ValueError("std_dev_multiplier must be positive.")
        if self.roe_buy_threshold <= self.roe_sell_threshold:
            raise ValueError("roe_buy_threshold must exceed roe_sell_threshold.")


def calculate_pb_roe_signal(
    *,
    quote: QuoteSnapshot,
    pb_history: Iterable[float],
    current_pb: float | None,
    roe: float | None,
    data_as_of: date | None,
    latest_completed_trading_day: date,
    has_position: bool,
    now: datetime | None = None,
    parameters: SignalParameters = SignalParameters(),
    buy_budget: float = 0.0,
    available_cash: float | None = None,
) -> SignalSnapshot:
    """Calculate a research signal without reading or mutating portfolio state."""

    now = now or datetime.now(timezone.utc)
    history = [float(value) for value in pb_history if _finite(value)]
    risks = _quote_risks(quote, now)
    common = {
        "symbol": quote.symbol,
        "current_pb": current_pb,
        "pb_middle": None,
        "pb_lower": None,
        "pb_upper": None,
        "distance_to_lower": None,
        "distance_to_upper": None,
        "roe": roe,
        "parameters": asdict(parameters),
        "data_as_of": data_as_of,
        "risk_states": tuple(risks),
    }

    data_errors = []
    if len(history) < parameters.pb_window:
        data_errors.append("INSUFFICIENT_PB_HISTORY")
    if not _finite(current_pb):
        data_errors.append("INVALID_PB")
    if not _finite(roe):
        data_errors.append("MISSING_ROE")
    if data_as_of is None or data_as_of < latest_completed_trading_day:
        data_errors.append("STALE_HISTORY")
    if "INVALID_PRICE" in risks or "STALE_QUOTE" in risks:
        data_errors.append("UNUSABLE_QUOTE")
    if data_errors:
        all_risks = tuple(dict.fromkeys([*risks, *data_errors]))
        return SignalSnapshot(
            action=SignalAction.NO_DATA,
            reason="Data is incomplete or stale; no signal generated.",
            **{**common, "risk_states": all_risks},
        )

    window = history[-parameters.pb_window :]
    middle = fmean(window)
    deviation = pstdev(window)
    lower = middle - parameters.std_dev_multiplier * deviation
    upper = middle + parameters.std_dev_multiplier * deviation
    current_pb_value = float(current_pb)
    roe_value = float(roe)

    if has_position and (current_pb_value >= middle or roe_value < parameters.roe_sell_threshold):
        action = SignalAction.SELL
        reason = "PB returned to its middle band or ROE fell below the sell threshold."
    elif has_position:
        action = SignalAction.HOLD
        reason = "The held position has not reached a sell condition."
    elif current_pb_value < lower and roe_value > parameters.roe_buy_threshold:
        action = SignalAction.BUY
        reason = "PB is below its lower band and ROE exceeds the buy threshold."
    else:
        action = SignalAction.WATCH
        reason = "The stock does not currently meet the PB and ROE buy conditions."

    quantity = 0
    if action is SignalAction.BUY:
        quantity = suggested_board_lot_quantity(
            budget=buy_budget,
            price=float(quote.price),
            available_cash=available_cash,
            blocked=bool(risks),
        )
        if quantity == 0 and buy_budget > 0:
            risks.append("NO_EXECUTABLE_BOARD_LOT")

    return SignalSnapshot(
        symbol=quote.symbol,
        action=action,
        reason=reason,
        current_pb=current_pb_value,
        pb_middle=middle,
        pb_lower=lower,
        pb_upper=upper,
        distance_to_lower=current_pb_value - lower,
        distance_to_upper=upper - current_pb_value,
        roe=roe_value,
        parameters=asdict(parameters),
        data_as_of=data_as_of,
        risk_states=tuple(risks),
        executable_quantity=quantity,
    )


def is_quote_stale(
    quote: QuoteSnapshot,
    now: datetime | None = None,
    stale_after: timedelta = timedelta(seconds=45),
) -> bool:
    """Return whether an open-market quote is beyond the freshness limit."""

    if quote.stale:
        return True
    if quote.market_status is not MarketStatus.OPEN:
        return False
    now = now or datetime.now(timezone.utc)
    quote_time, comparison_time = _comparable_times(quote.quote_time, now)
    return comparison_time - quote_time > stale_after


def suggested_board_lot_quantity(
    *,
    budget: float,
    price: float,
    available_cash: float | None = None,
    lot_size: int = 100,
    blocked: bool = False,
) -> int:
    """Return an affordable A-share board-lot quantity, or zero when blocked."""

    if blocked or budget <= 0 or price <= 0 or not math.isfinite(price) or lot_size <= 0:
        return 0
    spendable = min(budget, available_cash) if available_cash is not None else budget
    if spendable <= 0:
        return 0
    return math.floor(spendable / price / lot_size) * lot_size


def _quote_risks(quote: QuoteSnapshot, now: datetime) -> list[str]:
    risks = []
    if quote.price is None or not _finite(quote.price) or quote.price <= 0:
        risks.append("INVALID_PRICE")
    if is_quote_stale(quote, now):
        risks.append("STALE_QUOTE")
    if quote.market_status is MarketStatus.CLOSED:
        risks.append("MARKET_CLOSED")
    if quote.market_status is MarketStatus.PRE_OPEN:
        risks.append("MARKET_NOT_OPEN")
    if quote.market_status is MarketStatus.SUSPENDED or quote.suspended:
        risks.append("SUSPENDED")
    if quote.at_limit_up:
        risks.append("LIMIT_UP")
    if quote.at_limit_down:
        risks.append("LIMIT_DOWN")
    return risks


def _finite(value: object) -> bool:
    try:
        return value is not None and math.isfinite(float(value))
    except (TypeError, ValueError):
        return False


def _comparable_times(left: datetime, right: datetime) -> tuple[datetime, datetime]:
    if left.tzinfo is None and right.tzinfo is not None:
        right = right.replace(tzinfo=None)
    elif left.tzinfo is not None and right.tzinfo is None:
        left = left.replace(tzinfo=None)
    return left, right
