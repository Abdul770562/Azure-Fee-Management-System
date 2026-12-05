from datetime import date
from decimal import Decimal

import pytest

from fee_api.repository import (SQL_BY_ID, SQL_BY_OID, SQL_UPDATE, ConstraintViolation, DatabaseUnavailable, SqlFeeRepository)

ROW = ("S010", "Meher Singh", "B.Sc CS", Decimal("85000.00"), Decimal("40000.00"), date(2026, 11, 30))


class IntegrityError(Exception):
    pass


class FakeCursor:
    def __init__(self, conn):
        self.conn = conn
        self.rowcount = 1

    def execute(self, sql, params=()):
        self.conn.executed.append((sql, params))
        if self.conn.raise_on_update and sql.startswith("UPDATE"):
            raise self.conn.raise_on_update
        if sql.startswith("UPDATE"):
            self.rowcount = self.conn.update_rowcount

    def fetchone(self):
        return self.conn.row


class FakeConn:
    def __init__(self, row=ROW, update_rowcount=1, raise_on_update=None):
        self.row, self.update_rowcount, self.raise_on_update = row, update_rowcount, raise_on_update
        self.executed, self.closed, self.committed, self.rolled_back = [], False, False, False

    def cursor(self):
        return FakeCursor(self)

    def commit(self):
        self.committed = True

    def rollback(self):
        self.rolled_back = True

    def close(self):
        self.closed = True


def repo_with(conn, **kw):
    return SqlFeeRepository("cs", connect=lambda cs: conn, sleep=lambda s: None, **kw)


def test_select_is_parameterized_and_closes_connection():
    conn = FakeConn()
    evil = "S001' OR '1'='1"
    rec = repo_with(conn).get_by_student_id(evil)
    sql, params = conn.executed[0]
    assert sql == SQL_BY_ID and "?" in sql and evil not in sql and params == (evil,)
    assert rec.student_id == "S010" and rec.total_fee == Decimal("85000.00") and conn.closed


def test_oid_lookup_parameterized():
    conn = FakeConn()
    repo_with(conn).get_by_entra_oid("11111111-1111-1111-1111-111111111111")
    sql, params = conn.executed[0]
    assert sql == SQL_BY_OID and params == ("11111111-1111-1111-1111-111111111111",)


def test_not_found_returns_none():
    assert repo_with(FakeConn(row=None)).get_by_student_id("S404") is None


def test_update_parameterized_commit_and_concurrency_guard():
    conn = FakeConn()
    rec = repo_with(conn).update_fee("S010", Decimal("50000.00"), date(2027, 1, 1), Decimal("85000.00"))
    sql, params = conn.executed[0]
    assert sql == SQL_UPDATE and sql.count("?") == 4 and "TotalFee = ?" in sql
    assert params == (Decimal("50000.00"), date(2027, 1, 1), "S010", Decimal("85000.00"))
    assert conn.committed and conn.closed and rec is not None


def test_update_no_row_matched_rolls_back_and_returns_none():
    conn = FakeConn(update_rowcount=0)
    assert repo_with(conn).update_fee("S010", Decimal("1"), date(2027, 1, 1), Decimal("85000")) is None
    assert conn.rolled_back and not conn.committed and conn.closed


def test_integrity_error_becomes_constraint_violation():
    conn = FakeConn(raise_on_update=IntegrityError("CK_Students_Paid_LE_Total"))
    with pytest.raises(ConstraintViolation):
        repo_with(conn).update_fee("S010", Decimal("999999"), date(2027, 1, 1), Decimal("85000"))
    assert conn.rolled_back and conn.closed


def test_connect_retries_transient_then_succeeds():
    calls = {"n": 0}
    def connect(cs):
        calls["n"] += 1
        if calls["n"] < 3:
            raise Exception("Database 'db' is not currently available (40613)")
        return FakeConn()
    assert SqlFeeRepository("cs", connect=connect, sleep=lambda s: None).get_by_student_id("S010") is not None
    assert calls["n"] == 3


def test_connect_gives_up_after_retries():
    calls = {"n": 0}
    def connect(cs):
        calls["n"] += 1
        raise Exception("40613 not available")
    with pytest.raises(DatabaseUnavailable):
        SqlFeeRepository("cs", connect=connect, attempts=3, sleep=lambda s: None).get_by_student_id("S010")
    assert calls["n"] == 3


def test_non_transient_connect_error_not_retried():
    calls = {"n": 0}
    def connect(cs):
        calls["n"] += 1
        raise Exception("Login failed for user")
    with pytest.raises(Exception, match="Login failed"):
        SqlFeeRepository("cs", connect=connect, sleep=lambda s: None).get_by_student_id("S010")
    assert calls["n"] == 1
