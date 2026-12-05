"""Interactive admin fee update through APIM (demo): the administrator types a StudentID and a new PaidAmount.

  1 sign in as Administrator (browser, same flow as deployed_api_check)
  2 ask StudentID -> GET the record and show it
  3 ask new PaidAmount -> validate locally (number, >= 0, max 2 decimals, <= TotalFee)
  4 show before/after and ask for confirmation (type yes)  -> otherwise NOTHING is sent
  5 ONE PATCH {"PaidAmount": n}  (no automatic retry)  -> GET and show the updated record
  6 ask whether to restore the original amount (default: no; type 'restore' to do it)

The token and the APIM key (APIM_SUBSCRIPTION_KEY env var) stay in memory, go only to the project's APIM host
and are never printed. admin_update_demo.py (fixed S010 demo with automatic restore) is unchanged.
Usage (from api/): .\\.venv\\Scripts\\python.exe tools\\admin_interactive_update.py
"""
from __future__ import annotations

import json
import os
import sys
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Callable

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from tools.admin_update_demo import BASE_URL, real_request  # noqa: E402
from tools.deployed_api_check import APIM_HOST, KEY_ENV, STUDENT_ID_RE, acquire_token  # noqa: E402

Http = Callable[[str, str, dict, "bytes | None"], tuple]  # (method, url, headers, body) -> (status, bytes)
MAX_AMOUNT = Decimal("9999999999")

ERROR_TEXT = {
    400: "the API rejected the value as invalid",
    401: "token rejected or APIM subscription key missing/invalid",
    403: "not allowed: sign in with the Administrator account",
    404: "student not found",
    409: "update rejected (data rules, or the record changed meanwhile); re-read and try again",
    429: "APIM rate limit reached (20 calls/minute); wait a minute",
    500: "API internal error (for example the SQL firewall); nothing is confirmed",
    503: "database unavailable (auto-pause resuming or SQL firewall); nothing is confirmed",
}


def parse_amount(text: str, total: float) -> Decimal:
    """Return a valid PaidAmount or raise ValueError with a clear message."""
    cleaned = text.strip().replace(",", "").lstrip("\u20b9").strip()
    if cleaned.lower().startswith("rs"):
        cleaned = cleaned[2:].strip(". ")
    try:
        amount = Decimal(cleaned)
    except (InvalidOperation, ValueError):
        raise ValueError("enter a number such as 41000 or 41000.50") from None
    if not amount.is_finite():
        raise ValueError("enter a normal number")
    if amount < 0:
        raise ValueError("amount cannot be negative")
    if amount > MAX_AMOUNT:
        raise ValueError("amount is too large")
    if amount.as_tuple().exponent < -2:
        raise ValueError("at most 2 decimal places")
    if amount > Decimal(str(total)):
        raise ValueError(f"amount cannot exceed the total fee ({total:g})")
    return amount


def _body(amount: Decimal) -> bytes:
    return json.dumps({"PaidAmount": int(amount) if amount == amount.to_integral() else float(amount)}).encode()


def _show(say, title: str, d: dict) -> None:
    say(f"--- {title} ---")
    for label, key in (("Student", "studentId"), ("Name", "name"), ("Course", "course"), ("Total fee", "totalFee"),
                       ("Paid amount", "paidAmount"), ("Balance", "balance"), ("Due date", "dueDate"), ("Status", "status")):
        if key in d:
            say(f"  {label:<12}: {d[key]}")


def run(token: str, key: str, http: Http = real_request, ask: Callable[[str], str] = input,
        say: Callable[[str], None] = print) -> bool:
    if not APIM_HOST.match(BASE_URL) or not key:
        say("FAIL  missing key or wrong host; nothing sent")
        return False
    headers = {"Authorization": "Bearer " + token, "Ocp-Apim-Subscription-Key": key, "Accept": "application/json"}

    def call(method: str, sid: str, body: "bytes | None" = None):
        h = {**headers, "Content-Type": "application/json"} if body is not None else headers
        st, raw = http(method, f"{BASE_URL}students/{sid}/fee", h, body)
        try:
            data = json.loads(raw) if st == 200 else {}
        except ValueError:
            data = {}
        return st, data if isinstance(data, dict) else {}

    def fail(what: str, st: int) -> bool:
        say(f"FAIL  {what} [HTTP {st}]: {ERROR_TEXT.get(st, 'unexpected response')}")
        return False

    sid = ask("StudentID (for example S014): ").strip()
    if not STUDENT_ID_RE.fullmatch(sid):
        say("FAIL  StudentID must be 1-20 letters, digits, '_' or '-'; nothing was sent")
        return False

    st, before = call("GET", sid)
    if st != 200 or "paidAmount" not in before or "totalFee" not in before:
        return fail("could not read the record", st)
    _show(say, "Current record", before)

    amount = None
    for _ in range(3):
        try:
            amount = parse_amount(ask("New PaidAmount: "), float(before["totalFee"]))
            break
        except ValueError as exc:
            say(f"Invalid amount: {exc}")
    if amount is None:
        say("STOP  no valid amount entered; nothing was sent")
        return False

    say(f"About to change {sid} PaidAmount: {before['paidAmount']:g} -> {amount} (TotalFee and DueDate are not changed)")
    if ask("Type yes to submit this update: ").strip().lower() != "yes":
        say("CANCELLED  nothing was sent")
        return True

    st, _ = call("PATCH", sid, _body(amount))  # exactly one attempt, never retried automatically
    if st != 200:
        say("Nothing is confirmed as changed. Check the record before trying again.")
        return fail("update not applied", st)
    say(f"PASS  PATCH PaidAmount={amount} [HTTP 200]")

    st, after = call("GET", sid)
    if st != 200:
        return fail("update was sent but the record could not be re-read", st)
    _show(say, "Updated record", after)

    if ask("Restore the original amount? Type 'restore' to restore, anything else keeps the new value: ").strip().lower() == "restore":
        st, _ = call("PATCH", sid, _body(Decimal(str(before["paidAmount"]))))
        if st != 200:
            return fail("restore failed; the record may still hold the new amount", st)
        st, restored = call("GET", sid)
        if st != 200:
            return fail("restored but could not re-read", st)
        _show(say, "Record after restore", restored)
    else:
        say("The new value was kept (no restore).")
    return True


def main(argv=None, token_provider=None, http: Http = real_request, ask: Callable[[str], str] = input) -> int:
    key = os.environ.get(KEY_ENV)
    if not key:
        print(f"FAIL  {KEY_ENV} is not set; nothing was sent")
        return 2
    token = (token_provider or acquire_token)("admin", 600, Path(__file__).resolve().parent.parent / "local.settings.json")
    if not token:
        return 2
    try:
        ok = run(token, key, http, ask)
    except Exception as exc:  # noqa: BLE001 - never echo exception text (could contain URL/headers)
        print(f"FAIL  call error: {type(exc).__name__}")
        ok = False
    finally:
        token = key = None
    print(f"RESULT: {'PASS' if ok else 'FAIL'}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
