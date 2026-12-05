"""Controlled real-Entra authentication check (Phase 7D): browser Authorization Code + PKCE.

WHAT IT DOES
  1. Opens your browser to sign in to Entra (fee-demo-client, scope access_as_user only).
  2. Catches the redirect on http://localhost:<port> (one request, then stops listening).
  3. Exchanges the one-time code for an access token IN MEMORY.
  4. Validates the token with the project's own fee_api.auth code (real Entra signing keys) and exercises
     FeeService against an IN-MEMORY mock repository. No database, no Azure resource is contacted.

WHAT IT NEVER DOES
  - print, log, decode manually, save or transmit the access token, the authorization code or the PKCE verifier;
  - request openid/offline_access (so there is no ID token and no refresh token);
  - use a client secret, device-code flow, or any Entra/Azure write operation.
Only pass/fail, HTTP status codes, role names, scope names and booleans are printed.

Usage (from the api/ folder):  .\\.venv\\Scripts\\python.exe tools\\entra_pkce_check.py --role student|admin
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Callable, Optional

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))  # make fee_api importable when run as a script

from fee_api.auth import AuthError, AuthUnavailableError, ForbiddenError, TokenValidator, jwks_key_resolver  # noqa: E402
from fee_api.config import load_settings  # noqa: E402
from fee_api.handlers import FeeService  # noqa: E402
from fee_api.repository import StudentFee  # noqa: E402

# Tenant-specific identifiers come from environment variables (set them in your own shell; never commit real values).
#   FEE_DEMO_CLIENT_ID        client ID of the public "fee-demo-client" app registration
#   FEE_STUDENT_OID/ADMIN_OID object IDs of the student and administrator test users (compared, never printed)
#   FEE_STUDENT_LOGIN_HINT    optional sign-in name pre-filled in the browser for the student account
CLIENT_ID = os.environ.get("FEE_DEMO_CLIENT_ID", "<fee-demo-client-id>")
EXPECTED_OIDS = {
    "student": os.environ.get("FEE_STUDENT_OID", "<student-user-object-id>"),
    "admin": os.environ.get("FEE_ADMIN_OID", "<admin-user-object-id>"),
}
DEFAULT_LOGIN_HINT = {"student": os.environ.get("FEE_STUDENT_LOGIN_HINT") or None, "admin": None}
SCOPE_NAME = "access_as_user"
_UNRESERVED = re.compile(r"^[A-Za-z0-9\-._~]{43,128}$")


# ----------------------------------------------------------------------------- PKCE helpers (pure)
def generate_code_verifier(nbytes: int = 64) -> str:
    """RFC 7636: 43-128 chars from the unreserved set. 64 random bytes -> 86 chars."""
    return base64.urlsafe_b64encode(secrets.token_bytes(nbytes)).rstrip(b"=").decode("ascii")


def code_challenge_s256(verifier: str) -> str:
    return base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).rstrip(b"=").decode("ascii")


def build_authorize_url(tenant: str, client_id: str, redirect_uri: str, scope: str, state: str, challenge: str,
                        login_hint: Optional[str] = None) -> str:
    params = {
        "client_id": client_id, "response_type": "code", "redirect_uri": redirect_uri, "response_mode": "query",
        "scope": scope, "state": state, "code_challenge": challenge, "code_challenge_method": "S256",
        "prompt": "select_account",
    }
    if login_hint:
        params["login_hint"] = login_hint
    return f"https://login.microsoftonline.com/{tenant}/oauth2/v2.0/authorize?" + urllib.parse.urlencode(params)


def parse_callback(query: str, expected_state: str) -> tuple[Optional[str], Optional[str]]:
    """Returns (code, None) on success or (None, safe_error_label). Never returns/echoes server-supplied text."""
    q = urllib.parse.parse_qs(query, keep_blank_values=True)
    if "error" in q:
        err = q["error"][0]
        return None, "authorization_error:" + (err if re.fullmatch(r"[a-z_]{1,40}", err) else "unrecognised")
    state = q.get("state", [""])[0]
    if not hmac.compare_digest(state.encode(), expected_state.encode()):
        return None, "state_mismatch"
    code = q.get("code", [""])[0]
    if not code:
        return None, "no_code_returned"
    return code, None


def safe_token_error(body: bytes) -> str:
    """From a token-endpoint error body keep ONLY the OAuth error code and an AADSTS number (no free text)."""
    try:
        data = json.loads(body.decode("utf-8", "replace"))
    except ValueError:
        return "unparseable_error_body"
    code = data.get("error", "")
    code = code if re.fullmatch(r"[a-z_]{1,40}", str(code)) else "unrecognised"
    m = re.search(r"AADSTS\d{3,7}", str(data.get("error_description", "")))
    return code + (":" + m.group(0) if m else "")


# ----------------------------------------------------------------------------- in-memory mock repository
class MemRepo:
    """Stands in for Azure SQL. Records calls so the checks can prove what was (not) touched."""

    def __init__(self, oid_to_student: dict[str, str]):
        self.rows = {"S010": StudentFee("S010", "Meher Singh (mock)", "B.Sc CS", Decimal("85000.00"), Decimal("40000.00"), date(2026, 11, 30))}
        self.oid_to_student = oid_to_student
        self.calls: list[str] = []

    def get_by_student_id(self, sid):
        self.calls.append("get_by_student_id"); return self.rows.get(sid)

    def get_by_entra_oid(self, oid):
        self.calls.append("get_by_entra_oid"); sid = self.oid_to_student.get(oid); return self.rows.get(sid) if sid else None

    def update_fee(self, sid, paid, due, total):
        self.calls.append("update_fee")
        r = self.rows[sid]; self.rows[sid] = StudentFee(sid, r.name, r.course, r.total_fee, paid, due); return self.rows[sid]


# ----------------------------------------------------------------------------- scenarios (token stays in memory)
@dataclass
class Check:
    name: str
    ok: bool
    detail: str = ""


def run_scenarios(role: str, token: str, make_validator: Callable[..., TokenValidator], expected_oid: str,
                  today: date = date(2026, 12, 4)) -> list[Check]:
    out: list[Check] = []
    v = make_validator()
    try:
        principal = v.validate(token)
    except AuthUnavailableError:
        return [Check("token validation", False, "signing-key endpoint unreachable")]
    except (AuthError, ForbiddenError) as exc:
        return [Check("token validation (signature, issuer, audience, expiry, oid, scope)", False, str(exc))]
    out.append(Check("token validation (signature, issuer, audience, expiry, oid, scope)", True, "accepted by fee_api.auth"))
    want_role = "Student" if role == "student" else "Administrator"
    out.append(Check("roles", sorted(principal.roles) == [want_role], "roles=" + ",".join(sorted(principal.roles))))
    out.append(Check("delegated scope", SCOPE_NAME in principal.scopes, "scp=" + ",".join(sorted(principal.scopes))))
    out.append(Check("oid equals expected test-user object ID", principal.oid == expected_oid))

    repo = MemRepo({principal.oid: "S010"} if role == "student" else {})
    svc = FeeService(v, repo, today_fn=lambda: today)
    hdr = "Bearer " + token

    def status(r, want, label, **kw):
        out.append(Check(label, r.status == want, f"HTTP {r.status}"))

    if role == "student":
        r = svc.get_my_fee(hdr); status(r, 200, "GET /students/me/fee")
        out.append(Check("  returns the mapped mock record only", r.body.get("studentId") == "S010", "status=" + str(r.body.get("status"))))
        repo.calls.clear()
        status(svc.get_student_fee(hdr, "S010"), 403, "GET /students/{id}/fee is forbidden for Student")
        status(svc.update_student_fee(hdr, "S010", b'{"PaidAmount": 1000}'), 403, "PATCH /students/{id}/fee is forbidden for Student")
        out.append(Check("  forbidden calls made no repository access", repo.calls == [], f"calls={len(repo.calls)}"))
    else:
        status(svc.get_student_fee(hdr, "S010"), 200, "GET /students/{id}/fee")
        r = svc.update_student_fee(hdr, "S010", b'{"PaidAmount": 50000}')
        status(r, 200, "PATCH /students/{id}/fee (PaidAmount)")
        out.append(Check("  mock record updated", repo.rows["S010"].paid_amount == Decimal("50000.00")))
        repo.calls.clear()
        status(svc.update_student_fee(hdr, "S010", b'{"TotalFee": 1}'), 400, "PATCH with TotalFee is rejected")
        out.append(Check("  rejected update made no repository write", "update_fee" not in repo.calls))
        repo.calls.clear()
        status(svc.get_my_fee(hdr), 403, "GET /students/me/fee is forbidden for Administrator-only")
        out.append(Check("  forbidden call made no repository access", repo.calls == [], f"calls={len(repo.calls)}"))

    # negative checks with the SAME real token
    try:
        make_validator(audience="00000000-0000-0000-0000-000000000000").validate(token)
        out.append(Check("wrong-audience validator rejects the token", False, "token was accepted"))
    except AuthError as exc:
        out.append(Check("wrong-audience validator rejects the token", True, str(exc)))
    try:
        make_validator(required_scope="some.other.scope").validate(token)
        out.append(Check("wrong-required-scope validator refuses the token", False, "token was accepted"))
    except ForbiddenError:
        out.append(Check("wrong-required-scope validator refuses the token", True, "403"))
    except AuthError as exc:
        out.append(Check("wrong-required-scope validator refuses the token", False, str(exc)))
    return out


# ----------------------------------------------------------------------------- interactive part (not run by tests)
class _CallbackHandler(BaseHTTPRequestHandler):
    result: dict = {}

    def do_GET(self):  # noqa: N802
        query = urllib.parse.urlsplit(self.path).query
        if "code=" in query or "error=" in query:
            type(self).result["query"] = query
            body = b"<html><body><h3>Sign-in finished.</h3><p>You can close this tab and return to the terminal.</p></body></html>"
        else:
            body = b"<html><body>Waiting for sign-in...</body></html>"
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):  # the default logger would write the request line (with the code) to stderr
        pass


def _wait_for_callback(server: HTTPServer, timeout_s: int) -> Optional[str]:
    _CallbackHandler.result = {}
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline and "query" not in _CallbackHandler.result:
        server.timeout = max(1.0, min(5.0, deadline - time.monotonic()))
        server.handle_request()
    return _CallbackHandler.result.get("query")


def _exchange_code(tenant: str, code: str, verifier: str, redirect_uri: str, scope: str) -> str:
    data = urllib.parse.urlencode({
        "client_id": CLIENT_ID, "grant_type": "authorization_code", "code": code, "redirect_uri": redirect_uri,
        "code_verifier": verifier, "scope": scope,
    }).encode()
    req = urllib.request.Request(f"https://login.microsoftonline.com/{tenant}/oauth2/v2.0/token", data=data,
                                 headers={"Content-Type": "application/x-www-form-urlencoded"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raise RuntimeError("token endpoint rejected the request: " + safe_token_error(exc.read())) from None
    token = payload.get("access_token")
    if not isinstance(token, str) or not token:
        raise RuntimeError("token endpoint returned no access token")
    return token


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Controlled Entra Authorization Code + PKCE check (tokens never printed).")
    ap.add_argument("--role", choices=["student", "admin"], required=True)
    ap.add_argument("--timeout", type=int, default=600, help="seconds to wait for the browser sign-in")
    ap.add_argument("--login-hint", default=None)
    ap.add_argument("--settings", default=str(Path(__file__).resolve().parent.parent / "local.settings.json"))
    args = ap.parse_args(argv)

    values = json.loads(Path(args.settings).read_text(encoding="utf-8-sig"))["Values"]
    s = load_settings(values)
    scope = f"api://{s.api_audience}/{SCOPE_NAME}"
    hint = args.login_hint or DEFAULT_LOGIN_HINT[args.role]

    verifier = generate_code_verifier()
    state = secrets.token_urlsafe(24)
    server = HTTPServer(("127.0.0.1", 0), _CallbackHandler)
    redirect_uri = f"http://localhost:{server.server_address[1]}"
    url = build_authorize_url(s.tenant_id, CLIENT_ID, redirect_uri, scope, state, code_challenge_s256(verifier), hint)

    print(f"[{args.role}] Opening your browser for Entra sign-in (waiting up to {args.timeout}s). Tokens/codes are never printed.")
    if not webbrowser.open(url):
        print("Could not open a browser automatically. Open this sign-in URL manually (it contains no token):")
        print(url)
    try:
        query = _wait_for_callback(server, args.timeout)
    finally:
        server.server_close()
    if query is None:
        print("RESULT: FAIL - sign-in timed out (no redirect received)")
        return 2
    code, err = parse_callback(query, state)
    query = None
    if err:
        print(f"RESULT: FAIL - sign-in did not complete ({err})")
        return 2
    print("Sign-in: success (authorization code received; not shown)")

    try:
        token = _exchange_code(s.tenant_id, code, verifier, redirect_uri, scope)
    except RuntimeError as exc:
        print(f"RESULT: FAIL - {exc}")
        return 2
    finally:
        code = verifier = None

    def make_validator(audience: Optional[str] = None, required_scope: Optional[str] = None) -> TokenValidator:
        kwargs = {"required_scope": required_scope} if required_scope else {}
        return TokenValidator(audience or s.api_audience, s.issuer, jwks_key_resolver(s.jwks_uri), **kwargs)

    try:
        checks = run_scenarios(args.role, token, make_validator, EXPECTED_OIDS[args.role])
    finally:
        token = None

    for c in checks:
        print(f"{'PASS' if c.ok else 'FAIL'}  {c.name}" + (f"  [{c.detail}]" if c.detail else ""))
    ok = all(c.ok for c in checks)
    print(f"RESULT: {'PASS' if ok else 'FAIL'} ({sum(c.ok for c in checks)}/{len(checks)} checks)")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
