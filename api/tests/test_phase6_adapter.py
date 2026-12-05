"""HTTP adapter (function_app.py) exercised with mocked service wiring: headers/route params/body reach the service,
responses are JSON with no-store, and nothing reaches a database. No host, no network."""
import json
from decimal import Decimal

import pytest

func = pytest.importorskip("azure.functions")

from fee_api.auth import TokenValidator  # noqa: E402
from fee_api.handlers import FeeService  # noqa: E402
from tests.conftest import AUD, ISS, PUBLIC_KEY, STUDENT_OID, ADMIN_OID, TODAY, bearer, make_token  # noqa: E402
from tests.test_phase6_security import SpyRepo  # noqa: E402


@pytest.fixture
def adapter(monkeypatch):
    import function_app
    repo = SpyRepo()
    monkeypatch.setattr(function_app, "_service", FeeService(TokenValidator(AUD, ISS, lambda t: PUBLIC_KEY), repo, today_fn=lambda: TODAY))
    return function_app, repo


def call(builder, method, url, headers=None, body=b"", route_params=None):
    req = func.HttpRequest(method, url, headers=headers or {}, body=body, route_params=route_params or {})
    return builder.build().get_user_function()(req)


def test_my_fee_via_adapter(adapter):
    fa, repo = adapter
    r = call(fa.get_my_fee, "GET", "/api/students/me/fee", {"Authorization": bearer(make_token(oid=STUDENT_OID, roles=("Student",)))})
    assert r.status_code == 200 and r.mimetype == "application/json" and r.headers["Cache-Control"] == "no-store"
    assert json.loads(r.get_body())["studentId"] == "S010"


def test_admin_lookup_uses_route_param_and_update_uses_body(adapter):
    fa, repo = adapter
    h = {"Authorization": bearer(make_token(oid=ADMIN_OID, roles=("Administrator",)))}
    assert json.loads(call(fa.get_student_fee, "GET", "/x", h, route_params={"studentId": "S001"}).get_body())["studentId"] == "S001"
    r = call(fa.update_student_fee, "PATCH", "/x", h, b'{"PaidAmount": 60000}', {"studentId": "S010"})
    assert r.status_code == 200 and json.loads(r.get_body())["paidAmount"] == 60000.0
    r = call(fa.update_student_fee, "PATCH", "/x", h, b'{"TotalFee": 1}', {"studentId": "S010"})
    assert r.status_code == 400


def test_adapter_rejects_without_token_and_never_calls_database(adapter):
    fa, repo = adapter
    for b, m, p in ((fa.get_my_fee, "GET", {}), (fa.get_student_fee, "GET", {"studentId": "S001"}), (fa.update_student_fee, "PATCH", {"studentId": "S001"})):
        r = call(b, m, "/x", {}, b'{"PaidAmount": 1}', p)
        assert r.status_code == 401 and r.headers["WWW-Authenticate"] == "Bearer"
    assert repo.calls == []


def test_adapter_student_token_on_admin_route_is_403(adapter):
    fa, repo = adapter
    h = {"Authorization": bearer(make_token(oid=STUDENT_OID, roles=("Student",)))}
    assert call(fa.get_student_fee, "GET", "/x", h, route_params={"studentId": "S001"}).status_code == 403
    assert repo.calls == []
