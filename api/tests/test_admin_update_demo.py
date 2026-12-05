"""Offline tests for tools/admin_update_demo.py with a fake in-memory 'server'. No network, no sign-in."""
import ast
import json
from pathlib import Path

from tools import admin_update_demo as t

TOKEN, KEY = "eyJtoken-never-printed", "apim-key-never-printed"


class FakeServer:
    def __init__(self, paid=40000.0, due="2026-11-30", fail=None):
        self.paid, self.due, self.fail, self.log = paid, due, fail or {}, []

    def __call__(self, method, url, headers, body):
        n = len([1 for m, *_ in self.log if m == method]) + 1
        self.log.append((method, url, json.loads(body) if body else None, headers))
        if self.fail.get((method, n)):
            return self.fail[(method, n)], b"{}"
        if method == "PATCH":
            self.paid = json.loads(body)["PaidAmount"]
            return 200, b"{}"
        return 200, json.dumps({"paidAmount": self.paid, "totalFee": 85000.0, "dueDate": self.due, "status": "Overdue"}).encode()


def run(server):
    out = []
    return t.run_demo(TOKEN, KEY, server, out.append), out


def test_full_sequence_passes_and_restores():
    s = FakeServer()
    ok, out = run(s)
    assert ok and s.paid == 40000.0
    assert [m for m, *_ in s.log] == ["GET", "PATCH", "GET", "PATCH", "GET"]
    assert [b for m, u, b, h in s.log if m == "PATCH"] == [{"PaidAmount": 41000.0}, {"PaidAmount": 40000.0}]


def test_only_paid_amount_is_ever_sent_and_only_to_s010_via_apim():
    s = FakeServer(); run(s)
    for m, url, body, h in s.log:
        assert url == "https://apim-feemgmt-dwbvgl.azure-api.net/fee/students/S010/fee"
        assert body is None or set(body) == {"PaidAmount"}


def test_stops_without_writing_if_original_differs():
    for srv in (FakeServer(paid=1.0), FakeServer(due="2027-01-01")):
        ok, out = run(srv)
        assert not ok and all(m == "GET" for m, *_ in srv.log) and any("nothing was written" in l for l in out)


def test_update_failure_stops_without_restore_attempt():
    s = FakeServer(fail={("PATCH", 1): 403})
    ok, out = run(s)
    assert not ok and [m for m, *_ in s.log] == ["GET", "PATCH"]


def test_restore_attempted_even_if_verification_get_fails():
    s = FakeServer(fail={("GET", 2): 500})
    ok, out = run(s)
    assert not ok and s.paid == 40000.0 and [m for m, *_ in s.log].count("PATCH") == 2


def test_restore_failure_is_reported_and_stops():
    s = FakeServer(fail={("PATCH", 2): 500})
    ok, out = run(s)
    assert not ok and any("RESTORE FAILED" in l for l in out) and [m for m, *_ in s.log] == ["GET", "PATCH", "GET", "PATCH"]


def test_output_never_contains_token_or_key(capsys, monkeypatch):
    monkeypatch.setenv("APIM_SUBSCRIPTION_KEY", KEY)
    rc = t.main(token_provider=lambda *a: TOKEN, http=FakeServer())
    out = capsys.readouterr().out
    assert rc == 0 and TOKEN not in out and KEY not in out and "RESULT: PASS" in out


def test_missing_key_stops_before_sign_in(capsys, monkeypatch):
    monkeypatch.delenv("APIM_SUBSCRIPTION_KEY", raising=False)
    called = []
    assert t.main(token_provider=lambda *a: called.append(1)) == 2 and called == []


def test_error_text_not_echoed(capsys, monkeypatch):
    monkeypatch.setenv("APIM_SUBSCRIPTION_KEY", KEY)
    def boom(*a): raise RuntimeError("Bearer " + TOKEN)
    rc = t.main(token_provider=lambda *a: TOKEN, http=boom)
    out = capsys.readouterr().out
    assert rc == 1 and TOKEN not in out and "RuntimeError" in out


def test_static_no_printing_of_secrets():
    tree = ast.parse(Path(t.__file__).read_text(encoding="utf-8"))
    for call in (n for n in ast.walk(tree) if isinstance(n, ast.Call) and ast.unparse(n.func) in ("print", "say")):
        assert not {n.id for n in ast.walk(call) if isinstance(n, ast.Name)} & {"token", "key", "headers"}
