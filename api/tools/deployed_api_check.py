"""Call the DEPLOYED fee API with a real Entra token (browser Authorization Code + PKCE, same flow as entra_pkce_check).

  student: GET /students/me/fee        -> expect 200 and the S010 record (this also proves Function App -> Azure SQL works)
  admin  : GET /students/S010/fee      -> expect 200 and the S010 record

The access token lives only in memory and goes only into the Authorization header of HTTPS calls to the project's own
Function App host. It is never printed, logged or saved. Only HTTP status codes and fee fields are printed.

Usage (from api/):  .\\.venv\\Scripts\\python.exe tools\\deployed_api_check.py --role student
Through APIM:       add --base-url https://apim-feemgmt-<id>.azure-api.net/fee/ ; the APIM subscription key is read from the
                    APIM_SUBSCRIPTION_KEY environment variable of this process only (never printed, never sent elsewhere).
"""
from __future__ import annotations

import argparse
import json
import os
import re
import secrets
import sys
import time
import urllib.error
import urllib.request
import webbrowser
from datetime import date
from http.server import HTTPServer
from pathlib import Path
from typing import Callable, Optional

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fee_api.config import load_settings  # noqa: E402
from tools.entra_pkce_check import (  # noqa: E402
    CLIENT_ID, DEFAULT_LOGIN_HINT, SCOPE_NAME, _CallbackHandler, _exchange_code, _wait_for_callback,
    build_authorize_url, code_challenge_s256, generate_code_verifier, parse_callback,
)

DEFAULT_BASE_URL = "https://func-feemgmt-dwbvgl.azurewebsites.net/api/"
ALLOWED_HOST = re.compile(r"^https://func-feemgmt-[a-z0-9]+\.azurewebsites\.net/api/$")
APIM_HOST = re.compile(r"^https://apim-feemgmt-[a-z0-9]+\.azure-api\.net/fee/$")
KEY_ENV = "APIM_SUBSCRIPTION_KEY"
EXPECTED = {"studentId": "S010", "name": "Meher Singh", "course": "B.Sc Computer Science",
            "totalFee": 85000.0, "paidAmount": 40000.0, "balance": 45000.0, "status": "Overdue"}
SHOWN_FIELDS = ("studentId", "name", "course", "totalFee", "paidAmount", "balance", "dueDate", "status")
SAFE_HINTS = {
    401: "token rejected (check audience/issuer/scope) or APIM subscription key missing/invalid",
    429: "APIM rate limit reached (20 calls/minute); wait a minute and retry",
    403: "authenticated but not allowed (role or scope)",
    404: "student not found / identity not mapped",
    500: "API internal error or missing app setting",
    503: "database unavailable (SQL firewall, ODBC driver, credentials, or auto-pause resume)",
}

HttpFn = Callable[[str, dict, int], tuple]  # (url, headers, timeout) -> (status, body bytes)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):  # never follow a redirect with the Authorization header
        return None


def real_http(url: str, headers: dict, timeout: int):
    opener = urllib.request.build_opener(_NoRedirect)
    try:
        with opener.open(urllib.request.Request(url, headers=headers, method="GET"), timeout=timeout) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


STUDENT_ID_RE = re.compile(r"[A-Za-z0-9_-]{1,20}")  # same shape the API itself accepts


def route_for(role: str, student_id: Optional[str] = None) -> str:
    if role == "student":
        return "students/me/fee"
    return f"students/{student_id or 'S010'}/fee"


def check_base_url(base: str) -> str:
    if not (ALLOWED_HOST.match(base) or APIM_HOST.match(base)):
        raise ValueError("base URL must be the project's Function App (.../api/) or APIM gateway (.../fee/) over https (token is never sent elsewhere)")
    return base


def call_api(role: str, token: str, base_url: str, http: HttpFn = real_http, retry_wait: float = 30.0,
             sleep: Callable[[float], None] = time.sleep, api_key: Optional[str] = None,
             student_id: Optional[str] = None) -> list[tuple[bool, str]]:
    """Returns (ok, line) tuples. Prints nothing itself. Retries once on 503 (serverless DB may be resuming)."""
    route = route_for(role, student_id)
    url = check_base_url(base_url) + route
    headers = {"Authorization": "Bearer " + token, "Accept": "application/json"}
    if APIM_HOST.match(base_url):
        if not api_key:
            raise ValueError(f"{KEY_ENV} is required for the APIM gateway")
        headers["Ocp-Apim-Subscription-Key"] = api_key  # only ever sent to the project's APIM host
    status, body = http(url, headers, 200)
    if status == 503:
        sleep(retry_wait)
        status, body = http(url, headers, 200)
    out: list[tuple[bool, str]] = []
    out.append((status == 200, f"GET /{route}  [HTTP {status}]" + ("" if status == 200 else "  " + SAFE_HINTS.get(status, "unexpected response"))))
    if status != 200:
        out.append((False, "deployed app connected to Azure SQL: NO / not confirmed"))
        return out
    try:
        data = json.loads(body)
    except ValueError:
        return out + [(False, "response was not valid JSON")]
    shown = ", ".join(f"{k}={data.get(k)}" for k in SHOWN_FIELDS if k in data)
    out.append((True, "record: " + shown))
    if role == "admin" and student_id and student_id != "S010":
        # Custom lookup: the S010 sample values do not apply; just confirm we got the record we asked for.
        out.append((data.get("studentId") == student_id, f"returned record is for {student_id}"))
    else:
        mismatches = [k for k, v in EXPECTED.items() if data.get(k) != v]
        out.append((not mismatches, "S010 values match expected" if not mismatches else "values differ from expected: " + ", ".join(mismatches)))
    out.append((not ({"email", "entraObjectId"} & {k.lower() for k in data}), "response contains no email / Entra ID fields"))
    out.append((True, "deployed app connected to Azure SQL: YES (record read through the API)"))
    return out


def acquire_token(role: str, timeout_s: int, settings_path: Path) -> Optional[str]:
    values = json.loads(settings_path.read_text(encoding="utf-8-sig"))["Values"]
    s = load_settings(values)
    scope = f"api://{s.api_audience}/{SCOPE_NAME}"
    verifier, state = generate_code_verifier(), secrets.token_urlsafe(24)
    server = HTTPServer(("127.0.0.1", 0), _CallbackHandler)
    redirect_uri = f"http://localhost:{server.server_address[1]}"
    url = build_authorize_url(s.tenant_id, CLIENT_ID, redirect_uri, scope, state, code_challenge_s256(verifier), DEFAULT_LOGIN_HINT[role])
    print(f"[{role}] Opening your browser for Entra sign-in (up to {timeout_s}s). Tokens/codes are never printed.")
    if not webbrowser.open(url):
        print("Could not open a browser automatically. Open this sign-in URL manually (it contains no token):")
        print(url)
    try:
        query = _wait_for_callback(server, timeout_s)
    finally:
        server.server_close()
    if query is None:
        print("FAIL  sign-in timed out")
        return None
    code, err = parse_callback(query, state)
    if err:
        print(f"FAIL  sign-in did not complete ({err})")
        return None
    try:
        return _exchange_code(s.tenant_id, code, verifier, redirect_uri, scope)
    except RuntimeError as exc:
        print(f"FAIL  {exc}")
        return None


def main(argv=None, token_provider=None, http: HttpFn = real_http) -> int:
    ap = argparse.ArgumentParser(description="Call the deployed fee API with a real Entra token (token never printed).")
    ap.add_argument("--role", choices=["student", "admin"], required=True)
    ap.add_argument("--base-url", default=DEFAULT_BASE_URL)
    ap.add_argument("--student-id", default=None, help="admin only: read this student's record (GET only), e.g. S014")
    ap.add_argument("--timeout", type=int, default=600)
    ap.add_argument("--settings", default=str(Path(__file__).resolve().parent.parent / "local.settings.json"))
    args = ap.parse_args(argv)
    try:
        check_base_url(args.base_url)
    except ValueError as exc:
        print(f"FAIL  {exc}")
        return 2
    if args.student_id is not None:
        if args.role != "admin":
            print("FAIL  --student-id can only be used with --role admin; nothing was sent")
            return 2
        if not STUDENT_ID_RE.fullmatch(args.student_id):
            print("FAIL  --student-id must be 1-20 letters, digits, '_' or '-'; nothing was sent")
            return 2
    api_key = os.environ.get(KEY_ENV)
    if APIM_HOST.match(args.base_url) and not api_key:
        print(f"FAIL  {KEY_ENV} is not set (needed for the APIM gateway); nothing was sent")
        return 2
    token =(token_provider or acquire_token)(args.role, args.timeout, Path(args.settings))
    if not token:
        return 2
    try:
        results = call_api(args.role, token, args.base_url, http, api_key=api_key, student_id=args.student_id)
    except Exception as exc:  # noqa: BLE001 - never echo exception text (could contain URL/headers)
        print(f"FAIL  call error: {type(exc).__name__}")
        return 1
    finally:
        token = None
    for ok, line in results:
        print(f"{'PASS' if ok else 'FAIL'}  {line}")
    good = all(ok for ok, _ in results)
    print(f"RESULT: {'PASS' if good else 'FAIL'}")
    return 0 if good else 1


if __name__ == "__main__":
    sys.exit(main())
