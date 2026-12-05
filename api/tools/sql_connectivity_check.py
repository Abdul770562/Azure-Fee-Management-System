"""READ-ONLY SQL connectivity check that goes through the API's own SqlFeeRepository.

Performs exactly three SELECTs (via repository read methods) and nothing else:
  1. get_by_student_id("S010")        -> expected seeded record, Overdue
  2. get_by_entra_oid(<student oid>)  -> must be the same S010 record
  3. get_by_student_id("S999")        -> must be None
It never calls update_fee and issues no INSERT/UPDATE/DELETE.

Usage (only after explicit approval; needs a temporary firewall rule for your IP):
    .\\.venv\\Scripts\\python.exe tools\\sql_connectivity_check.py --secrets ..\\.secrets\\sql-admin.txt

The secrets file is `key=value` lines (server, login, password). The connection string is built in memory and
is NEVER printed. Output never contains the connection string, password, email addresses or Entra object IDs.
"""
from __future__ import annotations

import argparse
import re
import sys
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Callable, Optional

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))  # make fee_api importable when run as a script

from fee_api.repository import (  # noqa: E402
    ConstraintViolation,
    DatabaseUnavailable,
    SqlFeeRepository,
    StudentFee,
)
from fee_api.status import compute_status, today_ist  # noqa: E402

DATABASE = "db-feemgmt"
DRIVER = "ODBC Driver 18 for SQL Server"
EXPECTED_SERVER_PREFIX = "sql-feemgmt-"
STUDENT_ID = "S010"
MISSING_ID = "S999"
EXPECTED = {
    "name": "Meher Singh",
    "course": "B.Sc Computer Science",
    "total_fee": Decimal("85000.00"),
    "paid_amount": Decimal("40000.00"),
    "status": "Overdue",  # the seed sets the due date 3 days before the seed day (before today)
}


@dataclass
class Check:
    name: str
    ok: bool
    detail: str = ""


def read_secrets(path: Path) -> dict[str, str]:
    """Parse key=value lines. Values are returned to the caller only; nothing is printed here."""
    out: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        m = re.match(r"^(\w+)=(.*)$", line.strip())
        if m:
            out[m.group(1)] = m.group(2)
    return out


def _odbc_escape(value: str) -> str:
    return "{" + value.replace("}", "}}") + "}"


def build_connection_string(secrets: dict[str, str]) -> str:
    missing = [k for k in ("server", "login", "password") if not secrets.get(k)]
    if missing:
        raise ValueError("secrets file is missing required keys: " + ", ".join(missing))
    server = secrets["server"]
    if not server.startswith(EXPECTED_SERVER_PREFIX) or not re.fullmatch(r"[a-z0-9-]+", server):
        raise ValueError("secrets file server name is not the expected project server; refusing to connect")
    return (
        f"Driver={{{DRIVER}}};Server=tcp:{server}.database.windows.net,1433;Database={DATABASE};"
        f"Uid={_odbc_escape(secrets['login'])};Pwd={_odbc_escape(secrets['password'])};"
        "Encrypt=yes;TrustServerCertificate=no;Connection Timeout=30;"
    )


def _fee_summary(r: StudentFee) -> str:
    # Only fee fields; the repository record has no email or Entra ID.
    return f"{r.student_id} total={r.total_fee} paid={r.paid_amount} due={r.due_date.isoformat()}"


def _matches_expected(r: Optional[StudentFee], today) -> tuple[bool, str]:
    if r is None:
        return False, "no record returned"
    problems = []
    if r.student_id != STUDENT_ID:
        problems.append("student id differs")
    if r.name != EXPECTED["name"]:
        problems.append("name differs")
    if r.course != EXPECTED["course"]:
        problems.append("course differs")
    if r.total_fee != EXPECTED["total_fee"]:
        problems.append("total fee differs")
    if r.paid_amount != EXPECTED["paid_amount"]:
        problems.append("paid amount differs")
    status = compute_status(r.total_fee, r.paid_amount, r.due_date, today)
    if status != EXPECTED["status"]:
        problems.append(f"status is {status}, expected {EXPECTED['status']}")
    return (not problems), ("; ".join(problems) if problems else f"{_fee_summary(r)} status={status}")


def run_checks(repo, student_oid: str, today=None) -> list[Check]:
    """Read-only. `repo` only needs get_by_student_id / get_by_entra_oid; update_fee is never referenced."""
    today = today or today_ist()
    checks: list[Check] = []

    by_id = repo.get_by_student_id(STUDENT_ID)
    ok, detail = _matches_expected(by_id, today)
    checks.append(Check(f"get_by_student_id({STUDENT_ID}) returns the expected record", ok, detail))

    by_oid = repo.get_by_entra_oid(student_oid)
    ok2, detail2 = _matches_expected(by_oid, today)
    checks.append(Check("get_by_entra_oid(student test oid) returns the S010 record", ok2, detail2))
    checks.append(Check("both lookups return the identical record", by_id is not None and by_id == by_oid))

    missing = repo.get_by_student_id(MISSING_ID)
    checks.append(Check(f"get_by_student_id({MISSING_ID}) returns None", missing is None))
    return checks


def safe_error(exc: BaseException) -> str:
    """Error text with no connection string, credentials, or driver message (which may echo them)."""
    if isinstance(exc, DatabaseUnavailable):
        return "database unavailable after retries (auto-pause resume or firewall rule missing)"
    if isinstance(exc, ConstraintViolation):
        return "database rejected a statement"
    return f"{type(exc).__name__} (details withheld)"


def main(argv=None, repo_factory: Callable[[str], object] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Read-only SQL connectivity check via SqlFeeRepository.")
    ap.add_argument("--secrets", required=True, type=Path, help="path to the key=value secrets file (not displayed)")
    args = ap.parse_args(argv)

    from tools.entra_pkce_check import EXPECTED_OIDS  # the student test oid; compared, never printed

    try:
        conn_str = build_connection_string(read_secrets(args.secrets))
    except (OSError, ValueError) as exc:
        print(f"FAIL  configuration: {type(exc).__name__}: {exc if isinstance(exc, ValueError) else 'cannot read secrets file'}")
        return 2

    repo = (repo_factory or SqlFeeRepository)(conn_str)
    print("[sql] Connecting via SqlFeeRepository (read-only; 3 SELECTs). Connection string is never printed.")
    try:
        checks = run_checks(repo, EXPECTED_OIDS["student"])
    except Exception as exc:  # noqa: BLE001 - report generically; never echo driver text
        print(f"FAIL  connection/query: {safe_error(exc)}")
        return 1

    for c in checks:
        print(f"{'PASS' if c.ok else 'FAIL'}  {c.name}" + (f"  [{c.detail}]" if c.detail else ""))
    passed = sum(c.ok for c in checks)
    print(f"RESULT: {'PASS' if passed == len(checks) else 'FAIL'} ({passed}/{len(checks)} checks)")
    return 0 if passed == len(checks) else 1


if __name__ == "__main__":
    sys.exit(main())
