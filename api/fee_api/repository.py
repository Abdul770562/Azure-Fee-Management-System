"""Azure SQL access. Every statement is parameterized ('?'); no user value is ever concatenated into SQL."""
from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Callable, Optional, Protocol


@dataclass(frozen=True)
class StudentFee:
    student_id: str
    name: str
    course: str
    total_fee: Decimal
    paid_amount: Decimal
    due_date: date


class ConstraintViolation(Exception):
    """Database rejected the change (CHECK/FK/unique)."""


class DatabaseUnavailable(Exception):
    """Database could not be reached (e.g., serverless DB resuming from auto-pause)."""


class FeeRepository(Protocol):
    def get_by_student_id(self, student_id: str) -> Optional[StudentFee]: ...
    def get_by_entra_oid(self, oid: str) -> Optional[StudentFee]: ...
    def update_fee(self, student_id: str, paid_amount: Decimal, due_date: date, expected_total_fee: Decimal) -> Optional[StudentFee]: ...


_COLUMNS = "StudentID, Name, Course, TotalFee, PaidAmount, DueDate"
SQL_BY_ID = f"SELECT {_COLUMNS} FROM dbo.Students WHERE StudentID = ?"
SQL_BY_OID = f"SELECT {_COLUMNS} FROM dbo.Students WHERE EntraObjectId = ?"
# TotalFee in the WHERE clause = optimistic concurrency: no update if the fee changed since it was read.
SQL_UPDATE = "UPDATE dbo.Students SET PaidAmount = ?, DueDate = ? WHERE StudentID = ? AND TotalFee = ?"

# Azure SQL transient / resume-from-pause error numbers
_TRANSIENT_CODES = ("40613", "40197", "40501", "49918", "49919", "49920", "10928", "10929", "4060")


def _default_is_transient(exc: Exception) -> bool:
    text = str(exc)
    return any(code in text for code in _TRANSIENT_CODES) or "timeout" in text.lower()


def _default_connect(connection_string: str):
    import pyodbc  # imported lazily so unit tests need no ODBC driver

    return pyodbc.connect(connection_string, timeout=30)


class SqlFeeRepository:
    def __init__(
        self,
        connection_string: str,
        connect: Callable[[str], object] | None = None,
        attempts: int = 4,
        delay_seconds: float = 10.0,
        sleep: Callable[[float], None] = time.sleep,
        is_transient: Callable[[Exception], bool] = _default_is_transient,
    ):
        self._cs = connection_string
        self._connect = connect or _default_connect
        self._attempts = attempts
        self._delay = delay_seconds
        self._sleep = sleep
        self._is_transient = is_transient

    # ---- connection with retry for auto-pause cold starts -------------------------------------
    def _open(self):
        last: Exception | None = None
        for attempt in range(1, self._attempts + 1):
            try:
                return self._connect(self._cs)
            except Exception as exc:
                if not self._is_transient(exc):
                    raise
                last = exc
                if attempt < self._attempts:
                    self._sleep(self._delay)
        raise DatabaseUnavailable("database unavailable after retries") from last

    @staticmethod
    def _to_record(row) -> StudentFee:
        return StudentFee(row[0], row[1], row[2], Decimal(row[3]), Decimal(row[4]), row[5])

    def _select_one(self, sql: str, param: str) -> Optional[StudentFee]:
        conn = self._open()
        try:
            cur = conn.cursor()
            cur.execute(sql, (param,))
            row = cur.fetchone()
            return self._to_record(row) if row else None
        finally:
            conn.close()

    def get_by_student_id(self, student_id: str) -> Optional[StudentFee]:
        return self._select_one(SQL_BY_ID, student_id)

    def get_by_entra_oid(self, oid: str) -> Optional[StudentFee]:
        return self._select_one(SQL_BY_OID, oid)

    def update_fee(self, student_id: str, paid_amount: Decimal, due_date: date, expected_total_fee: Decimal) -> Optional[StudentFee]:
        conn = self._open()
        try:
            cur = conn.cursor()
            try:
                cur.execute(SQL_UPDATE, (paid_amount, due_date, student_id, expected_total_fee))
            except Exception as exc:
                conn.rollback()
                if type(exc).__name__ == "IntegrityError":
                    raise ConstraintViolation("database rejected the update") from exc
                raise
            if cur.rowcount == 0:
                conn.rollback()
                return None
            cur.execute(SQL_BY_ID, (student_id,))
            row = cur.fetchone()
            conn.commit()
            return self._to_record(row) if row else None
        finally:
            conn.close()
