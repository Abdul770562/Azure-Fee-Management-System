"""Input validation. Only PaidAmount and DueDate are updatable (Decision 7)."""
from __future__ import annotations

import json
import math
import re
from datetime import date
from decimal import Decimal, InvalidOperation

MAX_BODY_BYTES = 4096
ALLOWED_UPDATE_FIELDS = frozenset({"PaidAmount", "DueDate"})
MAX_AMOUNT = Decimal("9999999999.99")  # fits DECIMAL(12,2)
MIN_DUE = date(2000, 1, 1)
MAX_DUE = date(2100, 12, 31)
_STUDENT_ID = re.compile(r"[A-Za-z0-9_-]{1,20}")
_ISO_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")


class ValidationError(Exception):
    pass


def validate_student_id(value: object) -> str:
    if not isinstance(value, str) or not _STUDENT_ID.fullmatch(value):
        raise ValidationError("studentId must be 1-20 characters: letters, digits, '-' or '_'")
    return value


def _parse_amount(value: object) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        raise ValidationError("PaidAmount must be a number")
    if isinstance(value, float) and not math.isfinite(value):
        raise ValidationError("PaidAmount must be a finite number")
    try:
        amount = Decimal(str(value).strip())
    except InvalidOperation:
        raise ValidationError("PaidAmount must be a number") from None
    if not amount.is_finite():
        raise ValidationError("PaidAmount must be a finite number")
    if amount < 0:
        raise ValidationError("PaidAmount cannot be negative")
    if amount > MAX_AMOUNT:
        raise ValidationError("PaidAmount is too large")
    if amount != amount.quantize(Decimal("0.01")):
        raise ValidationError("PaidAmount can have at most 2 decimal places")
    return amount.quantize(Decimal("0.01"))


def _parse_due_date(value: object) -> date:
    if not isinstance(value, str) or not _ISO_DATE.fullmatch(value):
        raise ValidationError("DueDate must be an ISO date string YYYY-MM-DD")
    try:
        d = date.fromisoformat(value)
    except ValueError:
        raise ValidationError("DueDate is not a valid calendar date") from None
    if not (MIN_DUE <= d <= MAX_DUE):
        raise ValidationError("DueDate is outside the accepted range")
    return d


def parse_update_body(raw: bytes | str | None) -> dict:
    """Return {'paid_amount': Decimal?, 'due_date': date?}; raises ValidationError on anything else."""
    if raw is None:
        raise ValidationError("request body is required")
    if isinstance(raw, str):
        raw = raw.encode("utf-8")
    if len(raw) > MAX_BODY_BYTES:
        raise ValidationError("request body is too large")
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise ValidationError("request body must be valid JSON") from None
    if not isinstance(data, dict):
        raise ValidationError("request body must be a JSON object")
    unknown = sorted(set(data) - ALLOWED_UPDATE_FIELDS)
    if unknown:
        raise ValidationError("fields not allowed: " + ", ".join(k[:30] for k in unknown[:5]) + " (only PaidAmount and DueDate can be updated)")
    if not data:
        raise ValidationError("provide PaidAmount and/or DueDate")
    out: dict = {}
    if "PaidAmount" in data:
        out["paid_amount"] = _parse_amount(data["PaidAmount"])
    if "DueDate" in data:
        out["due_date"] = _parse_due_date(data["DueDate"])
    return out
