import json
from decimal import Decimal

import pytest

import tools.admin_interactive_update as m

TOKEN, KEY = "TOKEN-SECRET-123", "KEY-SECRET-456"
REC = {"studentId": "S014", "name": "Fictional", "course": "C", "totalFee": 85000.0, "paidAmount": 40000.0,
       "balance": 45000.0, "dueDate": "2026-11-30", "status": "Overdue"}


class Fake:
    """Fake APIM: keeps one record; records calls."""
    def __init__(self, rec=None, get_status=200, patch_status=200):
        self.rec, self.calls, self.get_status, self.patch_status = dict(rec or REC), [], get_status, patch_status

    def __call__(self, method, url, headers, body):
        self.calls.append((method, url, headers, body))
        if method == "GET":
            return self.get_status, json.dumps(self.rec).encode()
        if self.patch_status == 200:
            self.rec["paidAmount"] = json.loads(body)["PaidAmount"]
        return self.patch_status, b'{"error":"x","message":"SECRET-DETAIL"}'


def go(answers, http):
    out, it = [], iter(answers)
    ok = m.run(TOKEN, KEY, http, ask=lambda p: next(it), say=out.append)
    return ok, "\n".join(out)


def patches(http): return [c for c in http.calls if c[0] == "PATCH"]


def test_confirmed_update_then_keep_value():
    http = Fake()
    ok, text = go(["S014", "41000", "yes", "no"], http)
    assert ok and len(patches(http)) == 1 and json.loads(patches(http)[0][3]) == {"PaidAmount": 41000}
    assert http.calls[0][1].endswith("students/S014/fee") and "Updated record" in text and "no restore" in text
    assert http.rec["paidAmount"] == 41000
    assert TOKEN not in text and KEY not in text


def test_cancel_sends_no_patch():
    http = Fake()
    ok, text = go(["S014", "41000", "no"], http)
    assert ok and patches(http) == [] and "CANCELLED" in text


def test_explicit_restore():
    http = Fake()
    ok, text = go(["S014", "41000", "yes", "restore"], http)
    assert ok and len(patches(http)) == 2 and http.rec["paidAmount"] == 40000.0 and "after restore" in text


@pytest.mark.parametrize("bad", ["abc", "-5", "1.234", "99999999", "nan", "inf", ""])
def test_invalid_amounts_rejected_without_patch(bad):
    http = Fake()
    ok, text = go(["S014", bad, bad, bad], http)
    assert not ok and patches(http) == [] and "Invalid amount" in text


def test_amount_formats_accepted():
    assert m.parse_amount("41,000", 85000) == Decimal("41000")
    assert m.parse_amount("\u20b941000.50", 85000) == Decimal("41000.50")
    assert m.parse_amount("85000", 85000) == Decimal("85000")


@pytest.mark.parametrize("sid", ["", "S01/../x", "S 1", "x" * 21])
def test_bad_student_id_sends_nothing(sid):
    http = Fake()
    ok, _ = go([sid], http)
    assert not ok and http.calls == []


@pytest.mark.parametrize("status", [401, 403, 404, 429, 500, 503])
def test_read_errors_are_clear_and_stop(status):
    http = Fake(get_status=status)
    ok, text = go(["S014"], http)
    assert not ok and f"HTTP {status}" in text and "SECRET-DETAIL" not in text and patches(http) == []


@pytest.mark.parametrize("status", [400, 409, 403, 503])
def test_patch_error_no_retry_no_restore(status):
    http = Fake(patch_status=status)
    ok, text = go(["S014", "41000", "yes"], http)
    assert not ok and len(patches(http)) == 1 and f"HTTP {status}" in text and "SECRET-DETAIL" not in text
    assert "Nothing is confirmed" in text


def test_wrong_host_or_missing_key_sends_nothing(monkeypatch):
    http = Fake()
    assert not m.run(TOKEN, "", http, ask=lambda p: "", say=lambda s: None) and http.calls == []
    monkeypatch.setattr(m, "BASE_URL", "https://evil.example.com/fee/")
    assert not m.run(TOKEN, KEY, http, ask=lambda p: "", say=lambda s: None) and http.calls == []


def test_main_requires_key(monkeypatch, capsys):
    monkeypatch.delenv(m.KEY_ENV, raising=False)
    assert m.main(token_provider=lambda *a: "t") == 2
    assert "nothing was sent" in capsys.readouterr().out


def test_main_runs_and_never_prints_secrets(monkeypatch, capsys):
    monkeypatch.setenv(m.KEY_ENV, KEY)
    http, it = Fake(), iter(["S014", "41000", "yes", "no"])
    rc = m.main(token_provider=lambda *a: TOKEN, http=http, ask=lambda p: next(it))
    out = capsys.readouterr().out
    assert rc == 0 and "RESULT: PASS" in out and TOKEN not in out and KEY not in out
    assert all(c[2]["Ocp-Apim-Subscription-Key"] == KEY for c in http.calls)
