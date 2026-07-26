"""Exchange-aware trading-session helpers shared by data and forecasting."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pandas as pd


MARKET_TIMEZONE = ZoneInfo("Asia/Shanghai")


def latest_completed_trading_day(now: datetime | None = None) -> date:
    """Return the latest XSHG session whose official close has passed."""

    current = now or datetime.now(MARKET_TIMEZONE)
    if current.tzinfo is None:
        current = current.replace(tzinfo=MARKET_TIMEZONE)
    else:
        current = current.astimezone(MARKET_TIMEZONE)
    day = pd.Timestamp(current.date())
    try:
        import exchange_calendars as xcals

        calendar = xcals.get_calendar("XSHG")
        if calendar.is_session(day):
            close = calendar.session_close(day).tz_convert(MARKET_TIMEZONE).to_pydatetime()
            if current >= close:
                return day.date()
            return pd.Timestamp(calendar.previous_session(day)).date()
        return pd.Timestamp(calendar.date_to_session(day, direction="previous")).date()
    except (ImportError, ValueError, TypeError, KeyError):
        candidate = current.date()
        if current.time() < time(15):
            candidate -= timedelta(days=1)
        while candidate.weekday() >= 5:
            candidate -= timedelta(days=1)
        return candidate


def trading_sessions_after(after: str | date, count: int) -> pd.DatetimeIndex:
    """Resolve future XSHG sessions, with a weekday fallback for offline installs."""

    start = pd.Timestamp(after) + pd.Timedelta(days=1)
    end = start + pd.Timedelta(days=max(45, count * 4))
    try:
        import exchange_calendars as xcals

        sessions = xcals.get_calendar("XSHG").sessions_in_range(start, end)
        if getattr(sessions, "tz", None) is not None:
            sessions = sessions.tz_localize(None)
        result = pd.DatetimeIndex(sessions[:count])
    except (ImportError, ValueError, TypeError, KeyError):
        result = pd.bdate_range(start=start, periods=count)
    if len(result) != count:
        raise ValueError("Unable to resolve enough future trading sessions.")
    return result
