"""Fee status rules - docs/architecture.md section 4 (Decision 6; an interpretation).

Paid           : PaidAmount >= TotalFee
Overdue        : PaidAmount <  TotalFee and DueDate < today
Partially Paid : everything else, incl. zero paid before the due date
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

# India Standard Time has no DST; a fixed offset avoids needing the tzdata package on Windows.
IST = timezone(timedelta(hours=5, minutes=30), name="IST")

PAID = "Paid"
OVERDUE = "Overdue"
PARTIALLY_PAID = "Partially Paid"


def today_ist(now: datetime | None = None) -> date:
    """India-local business date (same convention as db/seed.sql)."""
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    return now.astimezone(IST).date()


def compute_status(total_fee: Decimal, paid_amount: Decimal, due_date: date, today: date) -> str:
    if paid_amount >= total_fee:
        return PAID
    if due_date < today:
        return OVERDUE
    return PARTIALLY_PAID
