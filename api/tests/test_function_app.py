import json

import pytest

func = pytest.importorskip("azure.functions")


def test_adapter_imports_and_registers_three_routes():
    import function_app
    functions = function_app.app.get_functions()
    names = {f.get_function_name() for f in functions}
    assert {"get_my_fee", "get_student_fee", "update_student_fee"} <= names
    assert {"reminder_timer", "reminder_orchestrator", "get_overdue_students", "send_reminder_activity"} <= names


def test_missing_configuration_returns_generic_500(monkeypatch):
    import function_app
    for k in ("ENTRA_TENANT_ID", "ENTRA_API_AUDIENCE", "SQL_CONNECTION_STRING"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(function_app, "_service", None)
    req = func.HttpRequest("GET", "/api/students/me/fee", headers={}, body=b"")
    resp = function_app.get_my_fee.build().get_user_function()(req) if hasattr(function_app.get_my_fee, "build") else function_app.get_my_fee(req)
    assert resp.status_code == 500
    assert "ENTRA" not in resp.get_body().decode() and json.loads(resp.get_body())["error"] == "internal_error"
