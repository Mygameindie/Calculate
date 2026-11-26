"""Date helpers for periods and recurring cycles."""

from __future__ import annotations

import calendar
from datetime import date, datetime, timedelta

from .errors import AppError


def today() -> date:
    return date.today()


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def parse_date(value) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value).strip()
    if "T" in text:
        text = text.split("T", 1)[0]
    if " " in text:
        text = text.split(" ", 1)[0]
    try:
        return date.fromisoformat(text)
    except ValueError:
        raise AppError("err_date_invalid", value=str(value)) from None


def add_months(d: date, months: int) -> date:
    m = d.month - 1 + months
    y = d.year + m // 12
    m = m % 12 + 1
    day = min(d.day, calendar.monthrange(y, m)[1])
    return date(y, m, day)


def add_cycle(d: date, cycle: str, anchor_day: int | None = None) -> date:
    if cycle == "weekly":
        return d + timedelta(days=7)
    months = {"monthly": 1, "quarterly": 3, "yearly": 12}[cycle]
    nxt = add_months(d, months)
    if anchor_day:
        last = calendar.monthrange(nxt.year, nxt.month)[1]
        nxt = nxt.replace(day=min(anchor_day, last))
    return nxt


def period_range(period: str, anchor: date) -> tuple[date, date]:
    """Inclusive start/end for daily, monthly or yearly periods."""
    if period == "daily":
        return anchor, anchor
    if period == "monthly":
        last = calendar.monthrange(anchor.year, anchor.month)[1]
        return anchor.replace(day=1), anchor.replace(day=last)
    if period == "yearly":
        return date(anchor.year, 1, 1), date(anchor.year, 12, 31)
    raise AppError("err_choice_invalid", field="period", value=period)


def next_period_start(period: str, d: date) -> date:
    start, end = period_range(period, d)
    return end + timedelta(days=1)
