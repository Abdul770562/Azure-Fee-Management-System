from datetime import date
from decimal import Decimal

import pytest

from fee_api.validation import ValidationError, parse_update_body, validate_student_id


@pytest.mark.parametrize("v", ["S001", "a-b_c", "X" * 20])
def test_student_id_ok(v):
    assert validate_student_id(v) == v


@pytest.mark.parametrize("v", ["", "X" * 21, "S 1", "S001;DROP TABLE Students", "S001' OR '1'='1", "../x", "S001\n", None, 5, "é"])
def test_student_id_rejected(v):
    with pytest.raises(ValidationError):
        validate_student_id(v)


def test_update_both_fields():
    r = parse_update_body(b'{"PaidAmount": 40000.50, "DueDate": "2027-01-15"}')
    assert r == {"paid_amount": Decimal("40000.50"), "due_date": date(2027, 1, 15)}


@pytest.mark.parametrize("body,expected", [
    ('{"PaidAmount": 1000}', Decimal("1000.00")),
    ('{"PaidAmount": "1000.5"}', Decimal("1000.50")),
    ('{"PaidAmount": 0}', Decimal("0.00")),
    ('{"PaidAmount": 9999999999.99}', Decimal("9999999999.99")),
])
def test_paid_amount_ok(body, expected):
    assert parse_update_body(body)["paid_amount"] == expected


def test_due_date_only():
    assert parse_update_body('{"DueDate": "2026-12-31"}') == {"due_date": date(2026, 12, 31)}


@pytest.mark.parametrize("body", [
    None, "", "not json", "[]", "5", '"x"', "null", "{}",
    '{"PaidAmount": -1}', '{"PaidAmount": true}', '{"PaidAmount": null}', '{"PaidAmount": [1]}', '{"PaidAmount": {"a":1}}',
    '{"PaidAmount": "abc"}', '{"PaidAmount": 10.123}', '{"PaidAmount": "NaN"}', '{"PaidAmount": "Infinity"}', '{"PaidAmount": 1e20}',
    '{"PaidAmount": 10000000000}',
    '{"DueDate": "2026-13-01"}', '{"DueDate": "2026-02-30"}', '{"DueDate": "03/12/2026"}', '{"DueDate": "2026-12-3"}',
    '{"DueDate": 20261203}', '{"DueDate": null}', '{"DueDate": "1999-12-31"}', '{"DueDate": "2101-01-01"}',
    '{"DueDate": "2026-12-03T00:00:00"}',
])
def test_invalid_bodies_rejected(body):
    with pytest.raises(ValidationError):
        parse_update_body(body)


@pytest.mark.parametrize("field", ["StudentID", "TotalFee", "Name", "Course", "Email", "EntraObjectId", "roles", "Role", "oid"])
def test_non_updatable_fields_rejected(field):
    with pytest.raises(ValidationError) as e:
        parse_update_body('{"%s": "x", "PaidAmount": 1}' % field)
    assert "not allowed" in str(e.value)


def test_oversized_body_rejected():
    with pytest.raises(ValidationError):
        parse_update_body('{"PaidAmount": 1, "x": "' + "a" * 5000 + '"}')


def test_invalid_utf8_rejected():
    with pytest.raises(ValidationError):
        parse_update_body(b"\xff\xfe\x00")
