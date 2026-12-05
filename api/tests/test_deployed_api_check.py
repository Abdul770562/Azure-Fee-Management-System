"""Offline tests for tools/deployed_api_check.py: fake HTTP and fake token. No network, no sign-in."""
import ast
import json
from pathlib import Path

import pytest

from tools import deployed_api_check as t

BASE = t.DEFAULT_BASE_URL
TOKEN = "eyJfake.token.value-should-never-appear"
GOOD = {"studentId": "S010", "name": "Meher Singh", "course": "B.Sc Computer Science", "totalFee": 85000.0,
        "paidAmount": 40000.0, "balance": 45000.0, "dueDate": "2026-11-30", "status": "Overdue", "asOf": "2026-12-04"}


def fake_http(status, body):
    calls = []
    def http(url, headers, timeout):
        calls.append((url, headers, timeout)); return status, json.dumps(body).encode() if not isinstance(body, bytes) else body
    http.calls = calls
    return http


def test_student_success_checks_and_route():
    http = fake_http(200, GOOD)
    res = t.call_api("student", TOKEN, BASE, http)
    assert all(ok for ok, _ in res) and http.calls[0][0] == BASE + "students/me/fee"
    assert http.calls[0][1]["Authorization"] == "Bearer " + TOKEN
    assert any("connected to Azure SQL: YES" in line for _, line in res)


def test_admin_route():
    http = fake_http(200, GOOD)
    t.call_api("admin", TOKEN, BASE, http)
    assert http.calls[0][0] == BASE + "students/S010/fee"


def test_wrong_values_fail():
    res = t.call_api("student", TOKEN, BASE, fake_http(200, {**GOOD, "paidAmount": 1.0}))
    assert not all(ok for ok, _ in res) and any("paidAmount" in line for _, line in res)


def test_email_field_in_response_fails():
    res = t.call_api("student", TOKEN, BASE, fake_http(200, {**GOOD, "email": "x@y.test"}))
    assert not all(ok for ok, _ in res)


@pytest.mark.parametrize("status", [401, 403, 404, 500, 503])
def test_error_statuses_give_safe_hint_and_no_sql_claim(status):
    res = t.call_api("student", TOKEN, BASE, fake_http(status, {"error": "x", "message": "SECRET-DETAIL"}), retry_wait=0, sleep=lambda s: None)
    text = "\n".join(line for _, line in res)
    assert f"HTTP {status}" in text and "SECRET-DETAIL" not in text and "NO / not confirmed" in text and not all(ok for ok, _ in res)


def test_503_is_retried_once_then_succeeds():
    seq = [(503, b"{}"), (200, json.dumps(GOOD).encode())]
    waits = []
    def http(url, headers, timeout): return seq.pop(0)
    res = t.call_api("student", TOKEN, BASE, http, sleep=waits.append)
    assert all(ok for ok, _ in res) and len(waits) == 1


def test_non_json_body_handled():
    res = t.call_api("student", TOKEN, BASE, fake_http(200, b"<html>"))
    assert not all(ok for ok, _ in res)


@pytest.mark.parametrize("bad", ["http://func-feemgmt-x.azurewebsites.net/api/", "https://evil.example.com/api/",
                                 "https://func-feemgmt-x.azurewebsites.net.evil.com/api/", "https://func-feemgmt-x.azurewebsites.net/api"])
def test_token_only_sent_to_project_https_host(bad):
    http = fake_http(200, GOOD)
    with pytest.raises(ValueError):
        t.call_api("student", TOKEN, bad, http)
    assert http.calls == []


def test_default_base_url_allowed():
    assert t.check_base_url(BASE) == BASE


def test_redirects_are_not_followed():
    assert t._NoRedirect().redirect_request(None, None, 301, "", {}, "http://x") is None


def test_main_output_never_contains_token(capsys):
    rc = t.main(["--role", "student"], token_provider=lambda role, to, p: TOKEN, http=fake_http(200, GOOD))
    out = capsys.readouterr().out
    assert rc == 0 and TOKEN not in out and "eyJ" not in out and "RESULT: PASS" in out and "Bearer" not in out


def test_main_failure_output_clean(capsys):
    def boom(url, headers, timeout): raise RuntimeError("Bearer " + TOKEN)
    rc = t.main(["--role", "admin"], token_provider=lambda role, to, p: TOKEN, http=boom)
    out = capsys.readouterr().out
    assert rc == 1 and TOKEN not in out and "RuntimeError" in out


def test_main_no_token_stops_without_calling(capsys):
    http = fake_http(200, GOOD)
    assert t.main(["--role", "student"], token_provider=lambda *a: None, http=http) == 2 and http.calls == []


def test_main_rejects_bad_base_url_before_sign_in(capsys):
    called = []
    rc = t.main(["--role", "student", "--base-url", "https://evil.example.com/api/"], token_provider=lambda *a: called.append(1))
    assert rc == 2 and called == []


def test_tool_never_prints_or_saves_token_statically():
    tree = ast.parse(Path(t.__file__).read_text(encoding="utf-8"))
    for call in (n for n in ast.walk(tree) if isinstance(n, ast.Call)):
        name = ast.unparse(call.func)
        used = {n.id for n in ast.walk(call) if isinstance(n, ast.Name)}
        if name == "print":
            assert not used & {"token", "headers", "code", "verifier", "query"}, used
        assert name not in ("open", "write_text", "write_bytes")
    assert not any(isinstance(n, ast.Attribute) and n.attr in ("write_text", "write_bytes") for n in ast.walk(tree))


# ---- APIM gateway support ---------------------------------------------------------------------
APIM = "https://apim-feemgmt-dwbvgl.azure-api.net/fee/"
KEY = "apim-key-should-never-appear"


def test_apim_call_sends_key_header_and_route():
    http = fake_http(200, GOOD)
    res = t.call_api("student", TOKEN, APIM, http, api_key=KEY)
    url, headers, _ = http.calls[0]
    assert all(ok for ok, _ in res) and url == APIM + "students/me/fee"
    assert headers["Ocp-Apim-Subscription-Key"] == KEY and headers["Authorization"] == "Bearer " + TOKEN


def test_function_host_never_receives_the_apim_key():
    http = fake_http(200, GOOD)
    t.call_api("student", TOKEN, BASE, http, api_key=KEY)
    assert "Ocp-Apim-Subscription-Key" not in http.calls[0][1]


def test_apim_without_key_refuses_before_any_call():
    http = fake_http(200, GOOD)
    with pytest.raises(ValueError):
        t.call_api("student", TOKEN, APIM, http)
    assert http.calls == []


@pytest.mark.parametrize("bad", ["http://apim-feemgmt-x.azure-api.net/fee/", "https://apim-feemgmt-x.azure-api.net.evil.com/fee/",
                                 "https://other.azure-api.net/fee/", "https://apim-feemgmt-x.azure-api.net/other/"])
def test_only_project_apim_host_allowed(bad):
    with pytest.raises(ValueError):
        t.check_base_url(bad)


def test_429_has_safe_hint():
    res = t.call_api("student", TOKEN, APIM, fake_http(429, {"message": "SECRET"}), api_key=KEY)
    text = "\n".join(line for _, line in res)
    assert "HTTP 429" in text and "rate limit" in text and "SECRET" not in text


def test_main_apim_uses_env_key_and_never_prints_it(capsys, monkeypatch):
    monkeypatch.setenv("APIM_SUBSCRIPTION_KEY", KEY)
    http = fake_http(200, GOOD)
    rc = t.main(["--role", "student", "--base-url", APIM], token_provider=lambda *a: TOKEN, http=http)
    out = capsys.readouterr().out
    assert rc == 0 and KEY not in out and TOKEN not in out and http.calls[0][1]["Ocp-Apim-Subscription-Key"] == KEY


def test_main_apim_without_env_key_stops_before_sign_in(capsys, monkeypatch):
    monkeypatch.delenv("APIM_SUBSCRIPTION_KEY", raising=False)
    called = []
    rc = t.main(["--role", "student", "--base-url", APIM], token_provider=lambda *a: called.append(1))
    assert rc == 2 and called == [] and "not set" in capsys.readouterr().out


def test_key_never_printed_statically():
    tree = ast.parse(Path(t.__file__).read_text(encoding="utf-8"))
    for call in (n for n in ast.walk(tree) if isinstance(n, ast.Call) and ast.unparse(n.func) == "print"):
        assert not {n.id for n in ast.walk(call) if isinstance(n, ast.Name)} & {"api_key", "headers", "token"}


def test_admin_custom_student_id_route_and_record_check():
    rec = {**GOOD, "studentId": "S014", "name": "Someone Else", "paidAmount": 0.0}
    http = fake_http(200, rec)
    res = t.call_api("admin", TOKEN, BASE, http, student_id="S014")
    assert http.calls[0][0] == BASE + "students/S014/fee" and len(http.calls) == 1
    assert all(ok for ok, _ in res) and any("returned record is for S014" in line for _, line in res)


def test_admin_custom_student_id_wrong_record_fails():
    res = t.call_api("admin", TOKEN, BASE, fake_http(200, GOOD), student_id="S014")  # server returned S010
    assert not all(ok for ok, _ in res)


def test_student_id_rejected_for_student_role_and_bad_values():
    called = []
    http = fake_http(200, GOOD)
    assert t.main(["--role", "student", "--student-id", "S014"], token_provider=lambda *a: called.append(1), http=http) == 2
    assert t.main(["--role", "admin", "--student-id", "S01/../x"], token_provider=lambda *a: called.append(1), http=http) == 2
    assert called == [] and http.calls == []


def test_main_admin_student_id_uses_get_only():
    rec = {**GOOD, "studentId": "S014"}
    http = fake_http(200, rec)
    rc = t.main(["--role", "admin", "--student-id", "S014"], token_provider=lambda role, to, p: TOKEN, http=http)
    assert rc == 0 and http.calls[0][0].endswith("students/S014/fee")
