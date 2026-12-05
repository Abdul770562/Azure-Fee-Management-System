"""Offline tests for the reminder workflow. No network, no Azure, no SMTP, no database."""
import ast
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from fee_api import reminders as r

TODAY = date(2026, 12, 4)
DUE = date(2026, 11, 30)
STUDENT = r.OverdueStudent("S010", "Meher Singh", "meher.singh@example.com", Decimal("85000.00"), Decimal("40000.00"), DUE)
SETTINGS = r.MailSettings("smtp.example.test", 587, "user", "s3cret-pw", "fees@example.test", None)


# ---- fake pyodbc connection -------------------------------------------------------------------
class Cur:
    def __init__(self, conn): self.c = conn; self.rowcount = 0
    def execute(self, sql, params=()):
        self.c.log.append((sql, tuple(params)))
        action = self.c.script.pop(0) if self.c.script else 0
        if isinstance(action, Exception):
            raise action
        self.rowcount = action if isinstance(action, int) else 0
        self._rows = action if isinstance(action, list) else []
    def fetchall(self): return self._rows


class Conn:
    def __init__(self, script): self.script, self.log, self.commits, self.rollbacks, self.closed = list(script), [], 0, 0, False
    def cursor(self): return Cur(self)
    def commit(self): self.commits += 1
    def rollback(self): self.rollbacks += 1
    def close(self): self.closed = True


def repo_with(script):
    conn = Conn(script)
    return r.SqlReminderRepository("cs", connect=lambda cs: conn, sleep=lambda s: None), conn


class IntegrityError(Exception):
    pass


# ---- SQL ----------------------------------------------------------------------------------------
def test_overdue_query_is_parameterized_select_and_maps_rows():
    rows = [("S010", "Meher Singh", "m@example.com", Decimal("85000"), Decimal("40000"), DUE)]
    repo, conn = repo_with([rows])
    out = repo.get_overdue_unreminded(TODAY, 50)
    assert out == [r.OverdueStudent("S010", "Meher Singh", "m@example.com", Decimal("85000"), Decimal("40000"), DUE)]
    sql, params = conn.log[0]
    assert sql.startswith("SELECT TOP (?)") and params == (50, TODAY) and conn.closed
    assert "NOT EXISTS" in sql and "r.Status <> 'Failed'" in sql and "PaidAmount < s.TotalFee" in sql and "DueDate < ?" in sql


def test_claim_inserts_new_row():
    repo, conn = repo_with([0, 1])  # reclaim touches 0 rows, insert adds 1
    assert repo.claim("S010", DUE, TODAY) is True and conn.commits == 1


def test_claim_reclaims_failed_row():
    repo, conn = repo_with([1])
    assert repo.claim("S010", DUE, TODAY) is True and len(conn.log) == 1 and conn.commits == 1


def test_claim_false_when_already_pending_or_sent():
    repo, conn = repo_with([0, 0])
    assert repo.claim("S010", DUE, TODAY) is False


def test_claim_false_on_race_unique_violation():
    repo, conn = repo_with([0, IntegrityError("dup")])
    assert repo.claim("S010", DUE, TODAY) is False and conn.rollbacks == 1


def test_claim_other_errors_propagate():
    repo, conn = repo_with([0, RuntimeError("boom")])
    with pytest.raises(RuntimeError):
        repo.claim("S010", DUE, TODAY)


def test_all_reminder_sql_is_parameterized_and_no_student_values_inlined():
    for sql in (r.SQL_OVERDUE, r.SQL_RECLAIM, r.SQL_CLAIM, r.SQL_MARK_SENT, r.SQL_MARK_FAILED):
        assert "?" in sql and "S010" not in sql and "{" not in sql
    assert "Status = 'Pending'" in r.SQL_MARK_SENT and "Status = 'Pending'" in r.SQL_MARK_FAILED


# ---- per-student flow ---------------------------------------------------------------------------
class FakeRepo:
    def __init__(self, claim=True): self._claim, self.events = claim, []
    def claim(self, *a): self.events.append("claim"); return self._claim
    def mark_sent(self, *a): self.events.append("sent")
    def mark_failed(self, *a): self.events.append("failed")


def test_send_reminder_success_marks_sent():
    repo, sent = FakeRepo(), []
    assert r.send_reminder(repo, STUDENT, TODAY, sent.append) == "sent"
    assert repo.events == ["claim", "sent"] and sent == [STUDENT]


def test_send_reminder_skips_when_not_claimed_and_sends_nothing():
    repo, sent = FakeRepo(claim=False), []
    assert r.send_reminder(repo, STUDENT, TODAY, sent.append) == "skipped"
    assert sent == [] and repo.events == ["claim"]


def test_send_failure_marks_failed_and_reraises_for_retry():
    repo = FakeRepo()
    def boom(s): raise ConnectionError("smtp down")
    with pytest.raises(ConnectionError):
        r.send_reminder(repo, STUDENT, TODAY, boom)
    assert repo.events == ["claim", "failed"]


# ---- email --------------------------------------------------------------------------------------
def test_message_content_and_static_subject():
    m = r.build_message(STUDENT, SETTINGS)
    body = m.get_content()
    assert m["Subject"] == "Fee payment reminder" and m["To"] == "meher.singh@example.com" and m["From"] == "fees@example.test"
    assert "Meher Singh" in body and "45000.00" in body and "2026-11-30" in body


def test_test_recipient_overrides_destination():
    s = r.MailSettings("h", 587, "u", "p", "f@x.test", "me@x.test")
    assert r.build_message(STUDENT, s)["To"] == "me@x.test"


def test_newline_in_name_cannot_inject_headers():
    evil = r.OverdueStudent("S1", "A\nBcc: x@y.test", "a@x.test", Decimal(10), Decimal(0), DUE)
    m = r.build_message(evil, SETTINGS)
    assert m["Bcc"] is None  # name only appears in the body


class FakeSMTP:
    instances = []
    def __init__(self, host, port, timeout): self.calls = []; FakeSMTP.instances.append(self); self.args = (host, port, timeout)
    def __enter__(self): return self
    def __exit__(self, *a): return False
    def starttls(self, context=None): self.calls.append("starttls"); assert context is not None
    def login(self, u, p): self.calls.append("login")
    def send_message(self, m): self.calls.append("send")


def test_send_smtp_uses_starttls_then_login_then_send():
    FakeSMTP.instances.clear()
    r.send_smtp(r.build_message(STUDENT, SETTINGS), SETTINGS, smtp_factory=FakeSMTP)
    assert FakeSMTP.instances[0].calls == ["starttls", "login", "send"] and FakeSMTP.instances[0].args == ("smtp.example.test", 587, 30)


def test_mail_settings_required_and_optional():
    with pytest.raises(r.MailConfigError) as e:
        r.load_mail_settings({"SMTP_HOST": "h"})
    assert "SMTP_USER" in str(e.value)
    s = r.load_mail_settings({"SMTP_HOST": "h", "SMTP_USER": "u", "SMTP_PASSWORD": "p", "SMTP_FROM": "f"})
    assert s.port == 587 and s.test_recipient is None


def test_student_dict_roundtrip_is_json_safe():
    import json
    assert r.OverdueStudent.from_dict(json.loads(json.dumps(STUDENT.to_dict()))) == STUDENT


# ---- orchestrator (driven manually; no Durable runtime) ----------------------------------------
df = pytest.importorskip("azure.durable_functions")


def _orchestrator():
    import reminder_functions as rf
    return rf.reminder_orchestrator.build().get_user_function().orchestrator_function


class Ctx:
    def __init__(self): self.calls = []
    def call_activity_with_retry(self, name, retry, payload):
        self.calls.append((name, retry, payload)); return (name, payload)


def _drive(gen, answers):
    """Feed results (or exceptions) into the generator; return its final value."""
    try:
        step = next(gen)
        for a in answers:
            step = gen.throw(a) if isinstance(a, Exception) else gen.send(a)
    except StopIteration as stop:
        return stop.value


def test_orchestrator_counts_sent_skipped_and_failed_and_keeps_going():
    ctx = Ctx()
    students = [STUDENT.to_dict() | {"student_id": f"S{i}"} for i in range(3)]
    gen = _orchestrator()(ctx)
    result = _drive(gen, [{"today": "2026-12-04", "students": students}, "sent", "skipped", RuntimeError("smtp down")])
    assert result == {"found": 3, "sent": 1, "skipped": 1, "failed": 1}
    names = [c[0] for c in ctx.calls]
    assert names == ["get_overdue_students", "send_reminder_activity", "send_reminder_activity", "send_reminder_activity"]


def test_orchestrator_uses_retry_policy_on_every_call():
    ctx = Ctx()
    gen = _orchestrator()(ctx)
    _drive(gen, [{"today": "2026-12-04", "students": [STUDENT.to_dict()]}, "sent"])
    for _, retry, _ in ctx.calls:
        assert retry.max_number_of_attempts == 3 and retry.first_retry_interval_in_milliseconds == 5000 and retry.backoff_coefficient == 2.0


def test_orchestrator_has_no_nondeterministic_calls():
    tree = ast.parse((Path(__file__).resolve().parent.parent / "reminder_functions.py").read_text(encoding="utf-8"))
    orch = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == "reminder_orchestrator")
    src = ast.unparse(orch)
    assert not any(bad in src for bad in ("datetime", "today_ist", "random", "uuid", "os.environ", "time.sleep", "requests"))


def test_no_logging_of_emails_or_passwords_in_workflow_files():
    base = Path(__file__).resolve().parent.parent
    for f in ("reminder_functions.py", "fee_api/reminders.py"):
        tree = ast.parse((base / f).read_text(encoding="utf-8"))
        for call in (n for n in ast.walk(tree) if isinstance(n, ast.Call)):
            fn = ast.unparse(call.func)
            if fn == "print" or fn.startswith("logging."):
                used = {n.id for n in ast.walk(call) if isinstance(n, ast.Name)} | {n.attr for n in ast.walk(call) if isinstance(n, ast.Attribute)}
                assert not used & {"email", "password", "settings", "student", "msg"}, (f, used)


# ---- batch limit and timer guard ---------------------------------------------------------------
@pytest.mark.parametrize("env,want", [
    ({}, 200), ({"REMINDER_BATCH_LIMIT": ""}, 200), ({"REMINDER_BATCH_LIMIT": "1"}, 1), ({"REMINDER_BATCH_LIMIT": " 5 "}, 5),
    ({"REMINDER_BATCH_LIMIT": "200"}, 200), ({"REMINDER_BATCH_LIMIT": "201"}, 200), ({"REMINDER_BATCH_LIMIT": "0"}, 200),
    ({"REMINDER_BATCH_LIMIT": "-3"}, 200), ({"REMINDER_BATCH_LIMIT": "abc"}, 200), ({"REMINDER_BATCH_LIMIT": "1.5"}, 200),
])
def test_batch_limit_parsing(env, want):
    assert r.batch_limit(env) == want


def test_limit_is_passed_to_the_overdue_query_as_a_parameter():
    repo, conn = repo_with([[]])
    repo.get_overdue_unreminded(TODAY, r.batch_limit({"REMINDER_BATCH_LIMIT": "1"}))
    assert conn.log[0][1] == (1, TODAY)


def test_get_overdue_activity_applies_env_limit(monkeypatch):
    import reminder_functions as rf
    seen = {}
    class FakeRepo2:
        def get_overdue_unreminded(self, today, limit): seen["limit"] = limit; return []
    monkeypatch.setattr(rf, "_repo", lambda: FakeRepo2())
    fn = rf.get_overdue_students.build().get_user_function()
    monkeypatch.setenv("REMINDER_BATCH_LIMIT", "1"); fn(None); assert seen["limit"] == 1
    monkeypatch.delenv("REMINDER_BATCH_LIMIT"); fn(None); assert seen["limit"] == 200


@pytest.mark.parametrize("val,want", [(None, False), ("", False), ("false", False), ("1", False), ("yes", False), ("true", True), (" TRUE ", True)])
def test_timer_enabled_only_for_true(val, want):
    env = {} if val is None else {"REMINDER_TIMER_ENABLED": val}
    assert r.timer_enabled(env) is want


def test_timer_does_not_start_a_run_unless_enabled(monkeypatch):
    import reminder_functions as rf

    def run(coro):  # no event loop needed: the coroutine never really suspends
        try:
            coro.send(None)
        except StopIteration:
            pass

    class Client:
        def __init__(self): self.started = []
        async def start_new(self, name): self.started.append(name); return "id"
    fn = rf.reminder_timer.build().get_user_function().__wrapped__  # the durable client middleware wraps the user code
    for val in (None, "false"):
        c = Client()
        monkeypatch.delenv("REMINDER_TIMER_ENABLED", raising=False)
        if val: monkeypatch.setenv("REMINDER_TIMER_ENABLED", val)
        run(fn(None, c)); assert c.started == []
    c = Client(); monkeypatch.setenv("REMINDER_TIMER_ENABLED", "true")
    run(fn(None, c)); assert c.started == ["reminder_orchestrator"]
