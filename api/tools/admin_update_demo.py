"""Controlled admin update demo through APIM on the fictional sample record S010 ONLY.

  1 GET   -> confirm original PaidAmount 40000 and DueDate 2026-11-30 (otherwise STOP, nothing is written)
  2 PATCH -> {"PaidAmount": 41000}   (only that field)
  3 GET   -> verify 41000, TotalFee and DueDate unchanged
  4 PATCH -> {"PaidAmount": 40000}   (restore; attempted whenever step 2 reported success)
  5 GET   -> verify 40000 restored

Uses the Administrator account (browser sign-in, PKCE, same as deployed_api_check). The token and the APIM key
(APIM_SUBSCRIPTION_KEY env var) stay in memory, are only sent to the project's APIM host and are never printed.
Usage (from api/): .\\.venv\\Scripts\\python.exe tools\\admin_update_demo.py
"""
from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Callable

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from tools.deployed_api_check import APIM_HOST, KEY_ENV, _NoRedirect, acquire_token  # noqa: E402

BASE_URL = "https://apim-feemgmt-dwbvgl.azure-api.net/fee/"
URL = BASE_URL + "students/S010/fee"
ORIGINAL_PAID, UPDATED_PAID, ORIGINAL_DUE, TOTAL = 40000.0, 41000.0, "2026-11-30", 85000.0

Http = Callable[[str, str, dict, "bytes | None"], tuple]  # (method, url, headers, body) -> (status, bytes)


def real_request(method: str, url: str, headers: dict, body):
    opener = urllib.request.build_opener(_NoRedirect)
    try:
        with opener.open(urllib.request.Request(url, headers=headers, data=body, method=method), timeout=200) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def _parse(body: bytes):
    try:
        return json.loads(body)
    except ValueError:
        return {}


def run_demo(token: str, key: str, http: Http = real_request, say: Callable[[str], None] = print) -> bool:
    if not APIM_HOST.match(BASE_URL) or not key:
        say("FAIL  missing key or wrong host; nothing sent")
        return False
    headers = {"Authorization": "Bearer " + token, "Ocp-Apim-Subscription-Key": key, "Accept": "application/json"}
    ok_all = True

    def get(label):
        st, body = http("GET", URL, headers, None)
        d = _parse(body) if st == 200 else {}
        say(f"{'PASS' if st == 200 else 'FAIL'}  {label}: GET [HTTP {st}]" + (f"  paid={d.get('paidAmount')} total={d.get('totalFee')} due={d.get('dueDate')} status={d.get('status')}" if d else ""))
        return st, d

    def patch(label, amount):
        data = json.dumps({"PaidAmount": amount}).encode()
        st, body = http("PATCH", URL, {**headers, "Content-Type": "application/json"}, data)
        say(f"{'PASS' if st == 200 else 'FAIL'}  {label}: PATCH PaidAmount={amount:g} [HTTP {st}]")
        return st

    st, d = get("1 before")
    if st != 200 or d.get("paidAmount") != ORIGINAL_PAID or d.get("dueDate") != ORIGINAL_DUE or d.get("totalFee") != TOTAL:
        say("STOP  original record is not PaidAmount 40000 / DueDate 2026-11-30 / TotalFee 85000; nothing was written")
        return False

    st = patch("2 update", UPDATED_PAID)
    if st != 200:
        say("STOP  update did not succeed; no restore needed by this tool (no write is confirmed). Check the record manually.")
        return False

    st, d = get("3 after update")
    verified = st == 200 and d.get("paidAmount") == UPDATED_PAID and d.get("dueDate") == ORIGINAL_DUE and d.get("totalFee") == TOTAL
    say(f"{'PASS' if verified else 'FAIL'}  3 update verified (PaidAmount 41000; TotalFee and DueDate unchanged)")
    ok_all &= verified

    rst = patch("4 restore", ORIGINAL_PAID)  # always attempted after a successful update
    if rst != 200:
        say("STOP  RESTORE FAILED: the record may still hold PaidAmount 41000. No further changes made.")
        return False

    st, d = get("5 after restore")
    restored = st == 200 and d.get("paidAmount") == ORIGINAL_PAID and d.get("dueDate") == ORIGINAL_DUE and d.get("totalFee") == TOTAL
    say(f"{'PASS' if restored else 'FAIL'}  5 original restored (PaidAmount 40000, DueDate 2026-11-30, TotalFee 85000)")
    return ok_all and restored


def main(argv=None, token_provider=None, http: Http = real_request) -> int:
    key = os.environ.get(KEY_ENV)
    if not key:
        print(f"FAIL  {KEY_ENV} is not set; nothing was sent")
        return 2
    token = (token_provider or acquire_token)("admin", 600, Path(__file__).resolve().parent.parent / "local.settings.json")
    if not token:
        return 2
    try:
        ok = run_demo(token, key, http)
    except Exception as exc:  # noqa: BLE001 - never echo exception text
        print(f"FAIL  call error: {type(exc).__name__}")
        ok = False
    finally:
        token = key = None
    print(f"RESULT: {'PASS' if ok else 'FAIL'}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
