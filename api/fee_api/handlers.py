"""Authorization + business logic. Framework-independent: takes raw header/body, returns ApiResponse."""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Callable

from .auth import (ROLE_ADMIN, ROLE_STUDENT, AuthError, AuthUnavailableError, ForbiddenError, Principal, TokenValidator, extract_bearer)
from .repository import ConstraintViolation, DatabaseUnavailable, FeeRepository, StudentFee
from .status import compute_status, today_ist
from .validation import ValidationError, parse_update_body, validate_student_id

log = logging.getLogger("fee_api")


@dataclass
class ApiResponse:
    status: int
    body: dict
    headers: dict = field(default_factory=dict)


def _err(status: int, code: str, message: str, headers: dict | None = None) -> ApiResponse:
    return ApiResponse(status, {"error": code, "message": message}, headers or {})


def fee_payload(rec: StudentFee, today: date) -> dict:
    """Public representation. Deliberately excludes Email and EntraObjectId."""
    cents = Decimal("0.01")
    return {
        "studentId": rec.student_id,
        "name": rec.name,
        "course": rec.course,
        "totalFee": float(rec.total_fee.quantize(cents)),
        "paidAmount": float(rec.paid_amount.quantize(cents)),
        "balance": float((rec.total_fee - rec.paid_amount).quantize(cents)),
        "dueDate": rec.due_date.isoformat(),
        "status": compute_status(rec.total_fee, rec.paid_amount, rec.due_date, today),
        "asOf": today.isoformat(),
    }


class FeeService:
    def __init__(self, validator: TokenValidator, repo: FeeRepository, today_fn: Callable[[], date] = today_ist):
        self._validator = validator
        self._repo = repo
        self._today = today_fn

    # ---- helpers -----------------------------------------------------------------------------
    def _authorize(self, auth_header: str | None, role: str) -> Principal:
        principal = self._validator.validate(extract_bearer(auth_header))
        if not principal.has_role(role):
            raise ForbiddenError(f"role '{role}' required")
        return principal

    def _guard(self, fn: Callable[[], ApiResponse]) -> ApiResponse:
        """Maps exceptions to safe HTTP responses (no stack traces, no internal details)."""
        try:
            return fn()
        except AuthError as exc:
            log.info("auth rejected: %s", exc)
            return _err(401, "unauthorized", "A valid bearer token is required.", {"WWW-Authenticate": "Bearer"})
        except AuthUnavailableError:
            log.error("token signing keys unavailable")
            return _err(503, "service_unavailable", "Authentication service is temporarily unavailable; retry shortly.", {"Retry-After": "20"})
        except ForbiddenError:
            return _err(403, "forbidden", "You are not allowed to perform this action.")
        except ValidationError as exc:
            return _err(400, "bad_request", str(exc))
        except DatabaseUnavailable:
            return _err(503, "service_unavailable", "Database is starting up; retry shortly.", {"Retry-After": "20"})
        except ConstraintViolation:
            return _err(409, "conflict", "The update was rejected by data rules.")
        except Exception:
            log.exception("unexpected error")
            return _err(500, "internal_error", "An unexpected error occurred.")

    # ---- endpoints ---------------------------------------------------------------------------
    def get_my_fee(self, auth_header: str | None) -> ApiResponse:
        """GET /students/me/fee - identity = validated token oid -> Students.EntraObjectId. No ID input accepted."""
        def run():
            principal = self._authorize(auth_header, ROLE_STUDENT)
            rec = self._repo.get_by_entra_oid(principal.oid)
            if rec is None:
                raise ForbiddenError("no student record linked to this identity")
            return ApiResponse(200, fee_payload(rec, self._today()))
        return self._guard(run)

    def get_student_fee(self, auth_header: str | None, student_id: object) -> ApiResponse:
        """GET /students/{id}/fee - administrators only."""
        def run():
            self._authorize(auth_header, ROLE_ADMIN)
            sid = validate_student_id(student_id)
            rec = self._repo.get_by_student_id(sid)
            if rec is None:
                return _err(404, "not_found", "Student not found.")
            return ApiResponse(200, fee_payload(rec, self._today()))
        return self._guard(run)

    def update_student_fee(self, auth_header: str | None, student_id: object, raw_body: bytes | str | None) -> ApiResponse:
        """PATCH /students/{id}/fee - administrators only; PaidAmount and/or DueDate only."""
        def run():
            admin = self._authorize(auth_header, ROLE_ADMIN)
            sid = validate_student_id(student_id)
            changes = parse_update_body(raw_body)
            current = self._repo.get_by_student_id(sid)
            if current is None:
                return _err(404, "not_found", "Student not found.")
            new_paid = changes.get("paid_amount", current.paid_amount)
            new_due = changes.get("due_date", current.due_date)
            if new_paid > current.total_fee:
                raise ValidationError("PaidAmount cannot exceed TotalFee")
            updated = self._repo.update_fee(sid, new_paid, new_due, current.total_fee)
            if updated is None:
                return _err(409, "conflict", "The record changed while updating; re-read and retry.")
            log.info("fee updated student=%s admin_oid=%s fields=%s", sid, admin.oid, sorted(changes))
            return ApiResponse(200, fee_payload(updated, self._today()))
        return self._guard(run)
