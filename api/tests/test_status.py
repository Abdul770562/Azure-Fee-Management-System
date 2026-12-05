from datetime import date, datetime, timezone
from decimal import Decimal

import pytest

from fee_api.status import IST, OVERDUE, PAID, PARTIALLY_PAID, compute_status, today_ist

D = Decimal
TODAY = date(2026, 12, 3)


@pytest.mark.parametrize("total,paid,due,expected", [
    ("85000", "85000", date(2026, 10, 4), PAID),          # fully paid, past due date -> still Paid
    ("85000", "85000", date(2027, 1, 1), PAID),           # fully paid, future
    ("100", "150", date(2026, 1, 1), PAID),               # overpaid defensive case
    ("0", "0", date(2026, 1, 1), PAID),                   # zero-fee edge
    ("85000", "40000", date(2026, 11, 30), OVERDUE),      # partially paid, past due
    ("55000", "0", date(2026, 11, 28), OVERDUE),          # unpaid, past due
    ("55000", "54999", date(2026, 12, 2), OVERDUE),       # one day late, Rs1 short
    ("120000", "0", date(2026, 12, 3), PARTIALLY_PAID),   # due today is NOT overdue
    ("105000", "52500", date(2026, 12, 4), PARTIALLY_PAID),
    ("60000", "0", date(2026, 12, 8), PARTIALLY_PAID),    # unpaid before due -> Partially Paid (documented interpretation)
])
def test_status_rules(total, paid, due, expected):
    assert compute_status(D(total), D(paid), due, TODAY) == expected


def test_seed_mix_matches_documented_counts():
    # (total, paid, due offset days) from db/seed.sql
    rows = [(85000,85000,-60),(60000,60000,-45),(90000,90000,10),(120000,120000,25),(110000,110000,-10),(150000,150000,40),
            (55000,0,-5),(105000,0,-20),(90000,0,-90),(85000,40000,-3),(60000,25000,-15),(150000,100000,-30),(110000,55000,-45),(120000,30000,-120),
            (55000,20000,7),(105000,50000,14),(90000,45000,30),(85000,60000,60),(60000,0,5),(150000,0,20),(110000,0,45),(120000,0,0),(55000,54999,-1),(105000,52500,1)]
    from datetime import timedelta
    counts = {}
    for t, p, off in rows:
        s = compute_status(D(t), D(p), TODAY + timedelta(days=off), TODAY)
        counts[s] = counts.get(s, 0) + 1
    assert counts == {PAID: 6, OVERDUE: 9, PARTIALLY_PAID: 9}


def test_today_ist_uses_india_date_not_utc():
    # 19:00 UTC on Dec 3 is 00:30 IST on Dec 4
    assert today_ist(datetime(2026, 12, 3, 19, 0, tzinfo=timezone.utc)) == date(2026, 12, 4)
    assert today_ist(datetime(2026, 12, 3, 18, 29, tzinfo=timezone.utc)) == date(2026, 12, 3)


def test_today_ist_requires_aware_datetime():
    with pytest.raises(ValueError):
        today_ist(datetime(2026, 12, 3, 10, 0))


def test_ist_offset():
    assert IST.utcoffset(None).total_seconds() == 5.5 * 3600
