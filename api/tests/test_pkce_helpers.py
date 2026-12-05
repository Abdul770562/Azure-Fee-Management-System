"""Offline tests for tools/entra_pkce_check.py: PKCE helpers, callback parsing, scenarios with LOCAL mock tokens.
No sign-in, no network, no real token."""
import re
import urllib.parse
from pathlib import Path

import pytest

from fee_api.auth import TokenValidator
from tests.conftest import AUD, ISS, PUBLIC_KEY, STUDENT_OID, ADMIN_OID, make_token
from tools import entra_pkce_check as t

# RFC 7636 Appendix B test vector
RFC_VERIFIER = "dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk"
RFC_CHALLENGE = "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM"


def test_rfc7636_standard_vector():
    assert t.code_challenge_s256(RFC_VERIFIER) == RFC_CHALLENGE


def test_verifier_is_random_and_rfc_compliant():
    a, b = t.generate_code_verifier(), t.generate_code_verifier()
    assert a != b and re.fullmatch(r"[A-Za-z0-9\-._~]{43,128}", a) and "=" not in a


def test_authorize_url_shape():
    url = t.build_authorize_url("tenant-x", "client-y", "http://localhost:5555", "api://aud/access_as_user", "st", RFC_CHALLENGE, "u@x")
    parts = urllib.parse.urlsplit(url)
    q = {k: v[0] for k, v in urllib.parse.parse_qs(parts.query).items()}
    assert parts.scheme == "https" and parts.netloc == "login.microsoftonline.com" and parts.path == "/tenant-x/oauth2/v2.0/authorize"
    assert q["response_type"] == "code" and q["code_challenge_method"] == "S256" and q["code_challenge"] == RFC_CHALLENGE
    assert q["redirect_uri"] == "http://localhost:5555" and q["scope"] == "api://aud/access_as_user" and q["state"] == "st"
    assert "client_secret" not in q and "code_verifier" not in q
    assert "openid" not in q["scope"] and "offline_access" not in q["scope"]      # no ID token / refresh token requested


def test_callback_success_and_failures():
    assert t.parse_callback("code=abc&state=S1", "S1") == ("abc", None)
    assert t.parse_callback("code=abc&state=OTHER", "S1") == (None, "state_mismatch")
    assert t.parse_callback("code=abc", "S1") == (None, "state_mismatch")
    assert t.parse_callback("state=S1", "S1") == (None, "no_code_returned")
    code, err = t.parse_callback("error=access_denied&error_description=secret+text+here&state=S1", "S1")
    assert code is None and err == "authorization_error:access_denied" and "secret" not in err
    assert t.parse_callback("error=<script>", "S1")[1] == "authorization_error:unrecognised"


def test_token_error_keeps_only_codes():
    body = b'{"error":"invalid_grant","error_description":"AADSTS70008: The provided authorization code has expired. Trace ID: 1234 user@example.com"}'
    out = t.safe_token_error(body)
    assert out == "invalid_grant:AADSTS70008" and "user@" not in out and "Trace" not in out
    assert t.safe_token_error(b"not json") == "unparseable_error_body"


def _validator_factory():
    def make(audience=None, required_scope=None):
        kw = {"required_scope": required_scope} if required_scope else {}
        return TokenValidator(audience or AUD, ISS, lambda tok: PUBLIC_KEY, **kw)
    return make


def test_student_scenarios_pass_with_local_mock_token():
    token = make_token(oid=STUDENT_OID, roles=("Student",))
    checks = t.run_scenarios("student", token, _validator_factory(), STUDENT_OID)
    failed = [c for c in checks if not c.ok]
    assert not failed, failed
    assert len(checks) >= 9


def test_admin_scenarios_pass_with_local_mock_token():
    token = make_token(oid=ADMIN_OID, roles=("Administrator",))
    checks = t.run_scenarios("admin", token, _validator_factory(), ADMIN_OID)
    assert not [c for c in checks if not c.ok]


def test_scenarios_report_failure_without_leaking_token():
    token = make_token(oid=STUDENT_OID, roles=("Student",), aud="api://wrong")
    checks = t.run_scenarios("student", token, _validator_factory(), STUDENT_OID)
    assert len(checks) == 1 and not checks[0].ok and token not in checks[0].detail and "InvalidAudienceError" in checks[0].detail


def test_wrong_role_detected():
    token = make_token(oid=STUDENT_OID, roles=("Administrator",))
    checks = t.run_scenarios("student", token, _validator_factory(), STUDENT_OID)
    assert any(not c.ok for c in checks)


def test_wrong_oid_detected():
    token = make_token(oid="77777777-7777-7777-7777-777777777777", roles=("Student",))
    checks = t.run_scenarios("student", token, _validator_factory(), STUDENT_OID)
    assert any(c.name.startswith("oid") and not c.ok for c in checks)


def test_source_never_prints_secrets():
    """Static (AST) guard: no print()/logging call in the tool references a variable that holds a secret."""
    import ast
    src = Path(t.__file__).read_text(encoding="utf-8")
    tree = ast.parse(src)
    forbidden = {"token", "access_token", "code", "verifier", "code_verifier", "query", "payload", "data", "resp", "body"}
    offenders = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            fn = node.func
            name = fn.id if isinstance(fn, ast.Name) else (fn.attr if isinstance(fn, ast.Attribute) else "")
            owner = fn.value.id if isinstance(fn, ast.Attribute) and isinstance(fn.value, ast.Name) else ""
            if name == "print" or owner in {"logging", "log", "logger"}:
                for sub in ast.walk(node):
                    if isinstance(sub, ast.Name) and sub.id in forbidden:
                        offenders.append((node.lineno, sub.id))
    assert not offenders, offenders
    assert "client_secret" not in src.split('"""', 2)[2]                     # no secret-based flow in code
    assert '"offline_access' not in src and '"openid' not in src            # no refresh/ID token scopes requested
    assert "device" not in src.split('"""', 2)[2].lower() or "device-code" in src  # no device-code flow code path
