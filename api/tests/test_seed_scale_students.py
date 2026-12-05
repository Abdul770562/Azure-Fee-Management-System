"""Offline tests for tools/seed_scale_students.py: no network, no Azure SQL, no ODBC driver, no secrets."""
import ast
import re
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from fee_api.status import compute_status
from tools import seed_scale_students as t

TODAY = date(2026, 12, 5)
TOOL = Path(t.__file__)
EXISTING_SAMPLE = {f"S{n:03d}" for n in range(1, 25)}


class FakeStore:
    """In-memory Students table that enforces the primary key like SQL Server (insert skips existing IDs)."""
    def __init__(self, sample=24, fail_after=None):
        self.rows = {sid: None for sid in sorted(EXISTING_SAMPLE)[:sample]}
        self.calls = []
        self.fail_after = fail_after

    def count_students(self): return len(self.rows)
    def generated_ids(self): return {k for k in self.rows if k.startswith(t.ID_PREFIX)}

    def insert_students(self, students):
        self.calls.append(len(students))
        staged = dict(self.rows)
        n = 0
        for i, s in enumerate(students):
            if self.fail_after is not None and i >= self.fail_after:
                raise RuntimeError("boom")  # transaction rolled back: staged is discarded
            if s.student_id not in staged:
                staged[s.student_id] = s
                n += 1
        self.rows = staged
        return n

    def summary(self, today):
        gen = [r for r in self.rows.values() if r]
        return {"total": len(self.rows), "generated": len(gen),
                "paid": sum(r.paid_amount >= r.total_fee for r in gen),
                "overdue": sum(r.paid_amount < r.total_fee and r.due_date < today for r in gen),
                "partially_paid": sum(r.paid_amount < r.total_fee and r.due_date >= today for r in gen)}


# ---- ID generation ---------------------------------------------------------------------------
def test_id_format_and_no_collision_with_samples():
    ids = [t.student_id_for(i) for i in range(1, 5001)]
    assert ids[0] == "SG00001" and ids[-1] == "SG05000"
    assert len(set(ids)) == 5000 and not (set(ids) & EXISTING_SAMPLE)
    assert all(re.fullmatch(r"SG\d{5}", i) and len(i) <= 20 for i in ids)


@pytest.mark.parametrize("bad", [0, -1, 100000])
def test_id_index_out_of_range(bad):
    with pytest.raises(ValueError):
        t.student_id_for(bad)


def test_generation_is_deterministic():
    assert t.generate_student(123, TODAY) == t.generate_student(123, TODAY)
    assert t.generate_student(123, TODAY) != t.generate_student(124, TODAY)


# ---- record validation -----------------------------------------------------------------------
def test_all_5000_generated_records_are_valid_and_fictional():
    emails = set()
    for i in range(1, 5001):
        s = t.generate_student(i, TODAY)
        assert t.validate_student(s) == [], s
        assert s.paid_amount <= s.total_fee and s.total_fee > 0
        assert s.email.endswith("@example.com")
        emails.add(s.email)
    assert len(emails) == 5000


def test_status_mix_covers_all_three_statuses_and_matches_status_logic():
    seen = {}
    for i in range(1, 5001):
        s = t.generate_student(i, TODAY)
        st = compute_status(s.total_fee, s.paid_amount, s.due_date, TODAY)
        seen[st] = seen.get(st, 0) + 1
    assert set(seen) == {"Paid", "Overdue", "Partially Paid"} and all(v > 500 for v in seen.values())


@pytest.mark.parametrize("change,msg", [
    ({"paid_amount": Decimal("100000")}, "paid exceeds total"),
    ({"paid_amount": Decimal("-1")}, "negative"),
    ({"email": "x@gmail.com"}, "email invalid"),
    ({"email": "bad address@example.com"}, "email invalid"),
    ({"name": "  "}, "name invalid"),
    ({"student_id": "S" * 21}, "student_id invalid"),
    ({"total_fee": Decimal("10.005")}, "DECIMAL"),
])
def test_validation_catches_bad_records(change, msg):
    s = t.generate_student(7, TODAY)
    bad = t.GeneratedStudent(**{**s.__dict__, **change})
    assert any(msg in p for p in t.validate_student(bad))


# ---- plan and idempotency --------------------------------------------------------------------
def test_plan_counts():
    assert len(t.plan_students(24, [], TODAY)) == 4976
    assert t.plan_students(5000, [], TODAY) == [] and t.plan_students(6000, [], TODAY) == []
    assert len(t.plan_students(0, [], TODAY, target=10)) == 10


def test_plan_skips_existing_generated_ids():
    plan = t.plan_students(27, {"SG00001", "SG00002", "SG00003"}, TODAY, target=30)
    assert [s.student_id for s in plan] == ["SG00004", "SG00005", "SG00006"]


def test_plan_target_bounds():
    for bad in (0, t.MAX_TARGET + 1):
        with pytest.raises(ValueError):
            t.plan_students(0, [], TODAY, target=bad)


def test_dry_run_writes_nothing_and_reports():
    store, out = FakeStore(), []
    assert t.run(store, False, TODAY, say=out.append) == 0
    assert store.calls == [] and store.count_students() == 24
    assert any("Records to insert: 4976" in line for line in out) and any("DRY-RUN" in line for line in out)


def test_execute_reaches_5000_and_second_run_inserts_nothing():
    store = FakeStore()
    assert t.run(store, True, TODAY, say=lambda s: None) == 4976
    assert store.count_students() == 5000 and EXISTING_SAMPLE <= set(store.rows)
    assert t.run(store, True, TODAY, say=lambda s: None) == 0   # idempotent
    assert store.count_students() == 5000 and len(store.calls) == 1


def test_resume_after_partial_previous_run_has_no_duplicates():
    store = FakeStore()
    t.run(store, True, TODAY, target=100, say=lambda s: None)       # earlier smaller run
    t.run(store, True, TODAY, target=5000, say=lambda s: None)
    assert store.count_students() == 5000 and len(store.generated_ids()) == 4976


def test_failure_rolls_back_everything():
    store = FakeStore(fail_after=10)
    with pytest.raises(RuntimeError):
        t.run(store, True, TODAY, say=lambda s: None)
    assert store.count_students() == 24


def test_existing_students_are_never_replaced():
    store = FakeStore()
    marker = object()
    store.rows["S001"] = marker
    t.run(store, True, TODAY, say=lambda s: None)
    assert store.rows["S001"] is marker


def test_verify_counts():
    store, out = FakeStore(), []
    assert not t.verify(store, TODAY, say=out.append)             # 24 < 5000
    t.run(store, True, TODAY, say=lambda s: None)
    assert t.verify(store, TODAY, say=out.append) and any("PASS" in line and "5000" in line for line in out)


# ---- command line, SQL text and safety ---------------------------------------------------------
def test_offline_plan_cli(capsys):
    assert t.main(["--assume-existing", "24"]) == 0
    out = capsys.readouterr().out
    assert "Records to insert: 4976" in out and "DRY-RUN" in out


def test_offline_plan_cannot_be_combined_with_execute(capsys):
    assert t.main(["--assume-existing", "24", "--execute"]) == 2


def test_requires_secrets_or_offline(capsys):
    assert t.main([]) == 2


def test_cli_defaults_to_dry_run_and_never_prints_secrets(tmp_path, capsys):
    f = tmp_path / "s.txt"
    f.write_text("server=sql-feemgmt-abc123\nlogin=fakeadmin\npassword=Zz9}pass{word!#\n")
    store = FakeStore()
    assert t.main(["--secrets", str(f)], store_factory=lambda cs: store) == 0
    out = capsys.readouterr().out
    assert store.calls == [] and "Zz9" not in out and "fakeadmin" not in out and "Pwd" not in out
    assert t.main(["--secrets", str(f), "--execute"], store_factory=lambda cs: store) == 0
    assert store.count_students() == 5000


def test_cli_verify_exit_code(tmp_path):
    f = tmp_path / "s.txt"
    f.write_text("server=sql-feemgmt-abc123\nlogin=a\npassword=b\n")
    assert t.main(["--secrets", str(f), "--verify"], store_factory=lambda cs: FakeStore()) == 1
    full = FakeStore(); t.run(full, True, TODAY, say=lambda s: None)
    assert t.main(["--secrets", str(f), "--verify"], store_factory=lambda cs: full) == 0


def test_wrong_server_is_refused(tmp_path, capsys):
    f = tmp_path / "s.txt"
    f.write_text("server=evil-server\nlogin=a\npassword=b\n")
    assert t.main(["--secrets", str(f)], store_factory=lambda cs: FakeStore()) == 1


def test_sql_is_insert_only_and_parameterized():
    sql = t.build_insert_sql(3)
    assert sql.count("?") == 21 and "WHERE NOT EXISTS" in sql and "(VALUES" in sql
    for text in (sql, t.SQL_COUNT, t.SQL_GENERATED_IDS, t.SQL_SUMMARY):
        assert not re.search(r"\b(DELETE|TRUNCATE|UPDATE|DROP|ALTER|MERGE|EXEC)\b", text, re.I)
    assert t.BATCH_ROWS * 7 < 2100


def test_tool_never_imports_email_or_reminder_code():
    tree = ast.parse(TOOL.read_text(encoding="utf-8"))
    names = set()
    for n in ast.walk(tree):
        if isinstance(n, ast.Import):
            names |= {a.name for a in n.names}
        elif isinstance(n, ast.ImportFrom):
            names.add(n.module or "")
    assert not any(x.startswith(("smtplib", "fee_api.reminders", "reminder_functions", "azure")) for x in names)
    src = TOOL.read_text(encoding="utf-8")
    assert not re.search(r"(Pwd|Password)\s*=\s*['\"][^'\"]+", src)


class _FakeCursor:
    def __init__(self, conn): self.conn, self.rowcount = conn, 0
    def execute(self, sql, params=()):
        self.conn.executed.append((sql, params)); self.rowcount = sql.count("(?, ?, ?, ?, ?, ?, ?)")
    def fetchone(self): return (0,)


class _FakeConn:
    def __init__(self): self.executed, self.committed, self.rolled, self.closed = [], 0, 0, False
    def cursor(self): return _FakeCursor(self)
    def commit(self): self.committed += 1
    def rollback(self): self.rolled += 1
    def close(self): self.closed = True


def test_sql_store_batches_in_one_transaction():
    conn = _FakeConn()
    store = t.SqlSeedStore("cs", connect=lambda cs: conn)
    rows = [t.generate_student(i, TODAY) for i in range(1, 601)]
    assert store.insert_students(rows) == 600
    assert [len(p) // 7 for _, p in conn.executed] == [250, 250, 100]
    assert conn.committed == 1 and conn.rolled == 0 and conn.closed


def test_sql_store_rolls_back_on_error():
    conn = _FakeConn()
    def boom(sql, params=()): raise RuntimeError("db error")
    conn.cursor = lambda: type("C", (), {"execute": staticmethod(boom), "rowcount": 0})()
    store = t.SqlSeedStore("cs", connect=lambda cs: conn)
    with pytest.raises(RuntimeError):
        store.insert_students([t.generate_student(1, TODAY)])
    assert conn.rolled == 1 and conn.committed == 0 and conn.closed
