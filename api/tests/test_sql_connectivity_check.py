"""Offline tests for tools/sql_connectivity_check.py. No network, no Azure SQL, no ODBC driver, no real secrets."""
import ast
import re
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from fee_api.repository import SqlFeeRepository, StudentFee, SQL_BY_ID, SQL_BY_OID
from fee_api.status import today_ist
from tools import sql_connectivity_check as t
from tools.entra_pkce_check import EXPECTED_OIDS

TOOL = Path(t.__file__)
FAKE_PASSWORD = "Zz9}pass{word!#"
FAKE_SECRETS = {"server": "sql-feemgmt-abc123", "login": "fakeadmin", "password": FAKE_PASSWORD}
STUDENT_OID = EXPECTED_OIDS["student"]


def s010(**kw):
    base = dict(student_id="S010", name="Meher Singh", course="B.Sc Computer Science", total_fee=Decimal("85000.00"),
                paid_amount=Decimal("40000.00"), due_date=today_ist() - timedelta(days=3))
    base.update(kw)
    return StudentFee(**base)


class FakeRepo:
    def __init__(self, by_id=None, by_oid=None):
        self.by_id, self.by_oid, self.calls = by_id or {}, by_oid or {}, []

    def get_by_student_id(self, sid):
        self.calls.append(("id", sid)); return self.by_id.get(sid)

    def get_by_entra_oid(self, oid):
        self.calls.append(("oid", "<oid>")); return self.by_oid.get(oid)


def good_repo():
    r = s010()
    return FakeRepo({"S010": r}, {STUDENT_OID: r})


# ---- checks -------------------------------------------------------------------------------
def test_all_checks_pass_with_expected_data():
    checks = t.run_checks(good_repo(), STUDENT_OID)
    assert len(checks) == 4 and all(c.ok for c in checks)


def test_exactly_the_three_reads_are_performed():
    repo = good_repo(); t.run_checks(repo, STUDENT_OID)
    assert repo.calls == [("id", "S010"), ("oid", "<oid>"), ("id", "S999")]


@pytest.mark.parametrize("change", [
    dict(name="Someone Else"), dict(course="Other"), dict(total_fee=Decimal("1.00")), dict(paid_amount=Decimal("0.00")),
    dict(due_date=date.today() + timedelta(days=30)),  # would be Partially Paid, not Overdue
])
def test_wrong_values_fail(change):
    r = s010(**change)
    checks = t.run_checks(FakeRepo({"S010": r}, {STUDENT_OID: r}), STUDENT_OID)
    assert not checks[0].ok


def test_oid_returning_different_record_fails():
    other = s010(student_id="S011")
    checks = t.run_checks(FakeRepo({"S010": s010()}, {STUDENT_OID: other}), STUDENT_OID)
    assert not checks[1].ok and not checks[2].ok


def test_unmapped_oid_fails():
    checks = t.run_checks(FakeRepo({"S010": s010()}, {}), STUDENT_OID)
    assert not checks[1].ok


def test_s999_present_fails():
    checks = t.run_checks(FakeRepo({"S010": s010(), "S999": s010(student_id="S999")}, {STUDENT_OID: s010()}), STUDENT_OID)
    assert not checks[3].ok


# ---- connection string --------------------------------------------------------------------
def test_connection_string_uses_driver18_encryption_and_escapes_password():
    cs = t.build_connection_string(FAKE_SECRETS)
    assert "Driver={ODBC Driver 18 for SQL Server}" in cs and "Encrypt=yes" in cs and "TrustServerCertificate=no" in cs
    assert "sql-feemgmt-abc123.database.windows.net,1433" in cs and "Database=db-feemgmt" in cs
    assert "Pwd={Zz9}}pass{word!#}" in cs  # '}' doubled per ODBC rules


@pytest.mark.parametrize("bad", [{}, {"server": "sql-feemgmt-x", "login": "a"}, {**FAKE_SECRETS, "server": "evil.example.com"},
                                 {**FAKE_SECRETS, "server": "sql-feemgmt-x;Server=other"}])
def test_bad_secrets_rejected_without_echoing_values(bad):
    with pytest.raises(ValueError) as e:
        t.build_connection_string(bad)
    assert "evil" not in str(e.value) and "other" not in str(e.value)


def test_read_secrets_parses_key_value(tmp_path):
    p = tmp_path / "s.txt"; p.write_text("server=a\nlogin=b\npassword=c=d\nnote line\n", encoding="utf-8")
    assert t.read_secrets(p) == {"server": "a", "login": "b", "password": "c=d"}


# ---- read-only through the REAL repository class with a fake pyodbc connection ------------
class FakeCursor:
    def __init__(self, log, rows): self.log, self.rows, self.rowcount = log, rows, 0
    def execute(self, sql, params=()): self.log.append((sql, params)); self._sql = sql; return self
    def fetchone(self):
        return self.rows.get(self._sql)


class FakeConn:
    def __init__(self, log, rows): self.log, self.rows, self.closed = log, rows, False
    def cursor(self): return FakeCursor(self.log, self.rows)
    def commit(self): self.log.append(("COMMIT", ()));
    def rollback(self): self.log.append(("ROLLBACK", ()))
    def close(self): self.closed = True


def test_through_real_repository_only_select_statements_are_issued():
    due = today_ist() - timedelta(days=3)
    row = ("S010", "Meher Singh", "B.Sc Computer Science", Decimal("85000.00"), Decimal("40000.00"), due)
    log: list = []
    repo = SqlFeeRepository("cs", connect=lambda cs: FakeConn(log, {SQL_BY_ID: None, SQL_BY_OID: row}), sleep=lambda s: None)
    # id lookup returns None for every id in this fake; only checking which SQL runs
    t.run_checks(repo, STUDENT_OID)
    sqls = [s for s, _ in log]
    assert sqls and all(s.lstrip().upper().startswith("SELECT") for s in sqls)
    assert not any(re.search(r"\b(UPDATE|INSERT|DELETE|MERGE|DROP|ALTER|CREATE|TRUNCATE|EXEC)\b", s, re.I) for s in sqls)
    assert not any(s in ("COMMIT", "ROLLBACK") for s in sqls)


# ---- output safety ------------------------------------------------------------------------
def _write_secrets(tmp_path):
    p = tmp_path / "s.txt"
    p.write_text("\n".join(f"{k}={v}" for k, v in FAKE_SECRETS.items()), encoding="utf-8")
    return p


def _assert_clean(out):
    assert FAKE_PASSWORD not in out and "fakeadmin" not in out and "Pwd" not in out and "Driver=" not in out
    assert "@" not in out and "example.com" not in out
    assert not re.search(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-", out)  # no GUIDs (Entra object IDs)
    assert STUDENT_OID not in out


def test_main_success_output_is_safe(tmp_path, capsys):
    rc = t.main(["--secrets", str(_write_secrets(tmp_path))], repo_factory=lambda cs: good_repo())
    out = capsys.readouterr().out
    assert rc == 0 and "RESULT: PASS (4/4 checks)" in out
    _assert_clean(out)


def test_main_failure_output_is_safe_and_driver_text_not_echoed(tmp_path, capsys):
    class Boom:
        def get_by_student_id(self, sid):
            raise RuntimeError(f"Login failed for user 'fakeadmin' Pwd={FAKE_PASSWORD} Driver=x")
    rc = t.main(["--secrets", str(_write_secrets(tmp_path))], repo_factory=lambda cs: Boom())
    out = capsys.readouterr().out
    assert rc == 1 and "FAIL" in out and "RuntimeError" in out
    _assert_clean(out)


def test_main_unreadable_secrets_is_clean(tmp_path, capsys):
    rc = t.main(["--secrets", str(tmp_path / "missing.txt")])
    out = capsys.readouterr().out
    assert rc == 2 and str(tmp_path) not in out


# ---- static guard: the tool can never write ----------------------------------------------
def test_tool_never_references_write_paths():
    tree = ast.parse(TOOL.read_text(encoding="utf-8"))
    names = {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)} | {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)}
    assert not names & {"update_fee", "SQL_UPDATE", "commit", "executemany", "execute", "cursor"}
    # the only repository methods used are the two reads
    used = {n.func.attr for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr.startswith("get_by")}
    assert used == {"get_by_student_id", "get_by_entra_oid"}


def test_tool_has_no_print_of_connection_string_or_secrets():
    tree = ast.parse(TOOL.read_text(encoding="utf-8"))
    banned = {"conn_str", "secrets", "password", "login"}
    for call in (n for n in ast.walk(tree) if isinstance(n, ast.Call) and getattr(n.func, "id", "") == "print"):
        used = {n.id for n in ast.walk(call) if isinstance(n, ast.Name)}
        assert not used & banned, used & banned
