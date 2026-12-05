"""Offline tests for tools/load_test_readonly.py: no network, no Azure, no real secrets."""
import ast
import json
import re
from datetime import date
from pathlib import Path

import pytest

from fee_api.status import compute_status
from tools import load_test_readonly as t
from tools.seed_scale_students import generate_student

SEED = date(2026, 12, 5)
TOKEN, KEY = "TOKEN-SECRET-123", "KEY-SECRET-456"
TOOL = Path(t.__file__)


def body_for(sid, seed=SEED, **change):
    if sid.startswith("SG"):
        g = generate_student(int(sid[2:]), seed)
        d = {"studentId": sid, "totalFee": float(g.total_fee), "paidAmount": float(g.paid_amount), "dueDate": g.due_date.isoformat()}
    else:
        d = {"studentId": sid, "totalFee": 85000.0, "paidAmount": 40000.0, "dueDate": "2026-11-30"}
    d["asOf"] = "2026-12-05"
    d["status"] = compute_status(t.Decimal(str(d["totalFee"])), t.Decimal(str(d["paidAmount"])), date.fromisoformat(d["dueDate"]), date(2026, 12, 5))
    d.update(change)
    return json.dumps(d).encode()


class FakeHttp:
    def __init__(self, status=200, bad_at=None, bad_status=429, wrong_at=None):
        self.calls, self.status, self.bad_at, self.bad_status, self.wrong_at = [], status, bad_at, bad_status, wrong_at

    def __call__(self, url, headers, timeout):
        self.calls.append((url, dict(headers)))
        n = len(self.calls)
        sid = url.split("/students/")[1].split("/")[0]
        if self.bad_at == n:
            return self.bad_status, b"{}"
        return 200, (body_for(sid, totalFee=1.0) if self.wrong_at == n else body_for(sid))


def run(http, **kw):
    out = []
    res, stop = t.run_load(TOKEN, KEY, http, sleep=lambda s: None, clock=lambda: 0.0, say=out.append, seed_date=SEED, **kw)
    return res, stop, "\n".join(out)


def test_pick_ids_distinct_spread_and_valid():
    ids = t.pick_ids()
    assert len(ids) == 30 == len(set(ids)) and ids[0] == "SG00001" and ids[27] == "SG04976" and ids[-2:] == ["S001", "S024"]
    assert all(re.fullmatch(r"(SG\d{5}|S\d{3})", i) for i in ids)


def test_full_run_is_get_only_through_apim_and_correct():
    http = FakeHttp()
    res, stop, out = run(http)
    assert stop is None and len(res) == 30 and all(r["status"] == 200 and r["correct"] is True for r in res)
    assert [r["stage"] for r in res].count(1) == 5 and [r["stage"] for r in res].count(2) == 10 and [r["stage"] for r in res].count(3) == 15
    assert all(c[0].startswith(t.BASE_URL + "students/") and c[0].endswith("/fee") for c in http.calls)
    assert len({c[0] for c in http.calls}) == 30                       # no repeats
    assert all(c[1]["Ocp-Apim-Subscription-Key"] == KEY and c[1]["Authorization"] == "Bearer " + TOKEN for c in http.calls)
    assert TOKEN not in out and KEY not in out


def test_pacing_and_stage_windows():
    sleeps = []
    http = FakeHttp()
    t.run_load(TOKEN, KEY, http, sleep=sleeps.append, clock=lambda: 0.0, say=lambda s: None, seed_date=SEED)
    assert sleeps.count(2.0) == 4 and sleeps.count(4.0) == 9 + 14 and sleeps.count(t.STAGE_WINDOW) == 2


def test_stops_on_429_without_further_requests():
    http = FakeHttp(bad_at=3, bad_status=429)
    res, stop, _ = run(http)
    assert len(http.calls) == 3 and "429" in stop and res[-1]["status"] == 429


@pytest.mark.parametrize("status", [401, 403, 500, 503])
def test_stops_on_any_error(status):
    http = FakeHttp(bad_at=2, bad_status=status)
    res, stop, _ = run(http)
    assert len(http.calls) == 2 and str(status) in stop


def test_stops_on_wrong_data():
    http = FakeHttp(wrong_at=4)
    res, stop, _ = run(http)
    assert len(http.calls) == 4 and "incorrect" in stop


def test_latency_stop_exempts_first_request():
    ticks = iter([0, 20, 20, 40, 40, 41])   # first call 20 s (exempt), second 20 s (stops)
    res, stop = t.run_load(TOKEN, KEY, FakeHttp(), sleep=lambda s: None, clock=lambda: 0.0, timer=lambda: next(ticks),
                           say=lambda s: None, seed_date=SEED)
    assert len(res) == 2 and "latency" in stop


def test_exception_in_http_counts_as_error_and_hides_text():
    def boom(url, headers, timeout): raise RuntimeError(f"secret {KEY}")
    res, stop, out = run(boom)
    assert len(res) == 1 and res[0]["status"] == -1 and KEY not in out


def test_refuses_direct_function_url_and_missing_key_and_oversized_stage():
    http = FakeHttp()
    with pytest.raises(ValueError):
        t.run_load(TOKEN, KEY, http, base_url="https://func-feemgmt-dwbvgl.azurewebsites.net/api/", say=lambda s: None)
    with pytest.raises(ValueError):
        t.run_load(TOKEN, "", http, say=lambda s: None)
    with pytest.raises(ValueError):
        t.run_load(TOKEN, KEY, http, stages=[(16, 1.0)], say=lambda s: None)
    assert http.calls == []


def test_check_record_detects_problems():
    assert t.check_record("SG00010", body_for("SG00010"), SEED)[0] is True
    assert t.check_record("SG00010", body_for("SG00011"), SEED)[0] is False            # wrong student
    assert t.check_record("SG00010", body_for("SG00010", paidAmount=1.0), SEED)[0] is False
    assert t.check_record("SG00010", body_for("SG00010", status="Paid"), SEED)[0] is False   # status contradicts the amounts
    assert t.check_record("SG00010", b"not json", SEED) == (False, None)
    assert t.check_record("S001", body_for("S001"), SEED)[0] is True


def test_summary_numbers():
    res = [{"id": f"x{i}", "stage": 1, "status": 200, "secs": s, "correct": True, "api_status": "Paid"} for i, s in enumerate([1.0, 0.1, 0.2, 0.3])]
    out = []
    t.summarize(res, None, out.append)
    text = "\n".join(out)
    assert "requests sent: 4 | HTTP 200: 4 | 429: 0" in text and "error rate: 0.0%" in text
    assert "max 1000" in text and "first request ms (cold-start candidate): 1000" in text and "excluding first: avg 200 median 200" in text


def test_main_plan_sends_nothing(capsys):
    http = FakeHttp()
    assert t.main(["--plan"], http=http) == 0 and http.calls == [] and "PLAN" in capsys.readouterr().out


def test_main_requires_key_and_apim(monkeypatch, capsys):
    monkeypatch.delenv(t.KEY_ENV, raising=False)
    assert t.main([], token_provider=lambda *a: TOKEN) == 2
    assert t.main(["--base-url", "https://func-feemgmt-dwbvgl.azurewebsites.net/api/"]) == 2


def test_main_full_run_exit_codes_and_no_secrets(monkeypatch, capsys):
    monkeypatch.setenv(t.KEY_ENV, KEY)
    assert t.main([], token_provider=lambda *a: TOKEN, http=FakeHttp(), sleep=lambda s: None) == 0
    out = capsys.readouterr().out
    assert "requests sent: 30" in out and TOKEN not in out and KEY not in out
    assert t.main([], token_provider=lambda *a: TOKEN, http=FakeHttp(bad_at=2), sleep=lambda s: None) == 1


def test_tool_has_no_write_or_email_code():
    src = TOOL.read_text(encoding="utf-8")
    assert not re.search(r"PATCH|POST|PUT|DELETE|smtplib|reminders", src.replace("not a stress test", ""))
    names = set()
    for n in ast.walk(ast.parse(src)):
        if isinstance(n, ast.ImportFrom):
            names.add(n.module or "")
    assert not any(x.startswith(("fee_api.reminders", "fee_api.repository", "smtplib")) for x in names)
