"""Seed FICTIONAL students until dbo.Students holds at least 5,000 rows (assignment scalability requirement).

Safe by design
  * DRY-RUN IS THE DEFAULT. Nothing is written unless you pass --execute.
  * INSERT only: each row is `INSERT ... WHERE NOT EXISTS (same StudentID)`. No DELETE / TRUNCATE / UPDATE / DROP,
    so existing students (S001-S024 and anything else) are never changed.
  * Idempotent: generated IDs are deterministic (SG00001, SG00002, ...), existing IDs are skipped and the number to
    insert is `target - current count`, so a second run inserts 0 rows.
  * One transaction: if anything fails the whole batch is rolled back (no partial seed).
  * Never sends e-mail and never imports the reminder/SMTP code. Generated addresses use the reserved domain example.com.
  * No secrets in source or output: the connection string is built in memory from a local key=value file
    (same format as .secrets/sql-admin.txt) and is never printed.

Modes (run from api/)
  offline plan, no database at all : seed_scale_students.py --assume-existing 24
  dry-run (one read-only SELECT)   : seed_scale_students.py --secrets ..\\.secrets\\sql-admin.txt
  real insert                      : seed_scale_students.py --secrets ..\\.secrets\\sql-admin.txt --execute
  verify only (read-only SELECTs)  : seed_scale_students.py --secrets ..\\.secrets\\sql-admin.txt --verify
Any mode that opens a database connection needs a SQL firewall rule for the machine running it. Do not run against
Azure SQL without explicit approval.
"""
from __future__ import annotations

import argparse
import re
import sys
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Callable, Iterable, Optional, Protocol

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fee_api.repository import SqlFeeRepository  # noqa: E402
from fee_api.status import today_ist  # noqa: E402
from tools.sql_connectivity_check import build_connection_string, read_secrets, safe_error  # noqa: E402

TARGET = 5000
MAX_TARGET = 20000
ID_PREFIX = "SG"          # "Student Generated"; the hand-made sample students use S001..S024, so no collision
ID_WIDTH = 5              # SG00001 ... (7 chars, well inside VARCHAR(20))
EMAIL_DOMAIN = "example.com"  # reserved for documentation: never delivers
BATCH_ROWS = 250          # 250 rows x 7 parameters = 1750 < SQL Server's 2100-parameter limit

FIRST = ["Aarav", "Vivaan", "Aditya", "Arnav", "Ishaan", "Reyansh", "Kabir", "Ayaan", "Krish", "Rudra",
         "Ananya", "Diya", "Saanvi", "Aadhya", "Myra", "Pari", "Kiara", "Navya", "Riya", "Meera",
         "Rahul", "Karan", "Nikhil", "Rohit", "Sameer", "Tanvi", "Pooja", "Neha", "Isha", "Sneha",
         "Farhan", "Zara", "Imran", "Sana", "Irfan", "Gurpreet", "Harleen", "Jasleen", "Arjun", "Devika"]
LAST = ["Sharma", "Verma", "Iyer", "Nair", "Reddy", "Rao", "Menon", "Pillai", "Kulkarni", "Joshi",
        "Desai", "Patel", "Shah", "Mehta", "Bose", "Banerjee", "Chatterjee", "Das", "Ghosh", "Sen",
        "Khan", "Siddiqui", "Qureshi", "Ansari", "Singh", "Gill", "Sandhu", "Kapoor", "Malhotra", "Chopra",
        "Agarwal", "Gupta", "Bhatt", "Trivedi", "Naidu", "Hegde", "Shetty", "Fernandes", "Dsouza", "Thomas"]
COURSES = [("B.Sc Computer Science", 85000), ("B.Com", 60000), ("BBA", 90000), ("M.Sc Data Science", 120000),
           ("B.Tech Mechanical", 110000), ("B.Tech Electronics", 105000), ("MBA", 150000), ("B.A. Economics", 55000),
           ("B.Tech Computer Science", 115000), ("B.Sc Physics", 50000), ("M.Com", 70000), ("BCA", 65000)]

_EMAIL_OK = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")  # same idea as CK_Students_Email_Format


@dataclass(frozen=True)
class GeneratedStudent:
    student_id: str
    name: str
    course: str
    total_fee: Decimal
    paid_amount: Decimal
    due_date: date
    email: str

    def as_row(self) -> tuple:
        return (self.student_id, self.name, self.course, self.total_fee, self.paid_amount, self.due_date, self.email)


# ---- generation (pure, deterministic: the same index always gives the same student) -------------
def student_id_for(index: int) -> str:
    if index < 1 or index >= 10 ** ID_WIDTH:
        raise ValueError("index out of range")
    return f"{ID_PREFIX}{index:0{ID_WIDTH}d}"


def generate_student(index: int, today: date) -> GeneratedStudent:
    """Scenario by index (per 20): 5 Paid, 7 Overdue, 8 Partially Paid (not yet due). Due dates are relative to `today`."""
    sid = student_id_for(index)
    first = FIRST[(index * 7) % len(FIRST)]
    last = LAST[(index * 13 + index // len(FIRST)) % len(LAST)]
    initial = chr(ord("A") + (index * 5) % 26)
    course, fee = COURSES[(index * 5) % len(COURSES)]
    total = Decimal(fee) + Decimal(500 * (index % 7))  # multiples of 500 keep 10% steps exact
    scenario = index % 20
    if scenario < 5:                                    # Paid
        paid, offset = total, (index * 13) % 101 - 40   # due -40..+60
    elif scenario < 12:                                 # Overdue: some paid, due date in the past
        paid, offset = total * Decimal((index * 3) % 9) / Decimal(10), -(1 + (index * 7) % 40)
    else:                                               # Partially Paid: due in the future (may be zero paid)
        paid, offset = total * Decimal((index * 3) % 10) / Decimal(10), 1 + (index * 11) % 120
    return GeneratedStudent(sid, f"{first} {initial}. {last}", course, total.quantize(Decimal("0.01")),
                            paid.quantize(Decimal("0.01")), today + timedelta(days=offset),
                            f"{sid.lower()}@{EMAIL_DOMAIN}")


def validate_student(s: GeneratedStudent) -> list[str]:
    """Mirror of the table's CHECK constraints plus column sizes. Empty list = valid."""
    p = []
    if not s.student_id.strip() or len(s.student_id) > 20 or not re.fullmatch(r"[A-Za-z0-9_-]{1,20}", s.student_id):
        p.append("student_id invalid")
    if not s.name.strip() or len(s.name) > 100:
        p.append("name invalid")
    if not s.course.strip() or len(s.course) > 100:
        p.append("course invalid")
    if s.total_fee < 0 or s.paid_amount < 0:
        p.append("negative amount")
    if s.paid_amount > s.total_fee:
        p.append("paid exceeds total")
    for v in (s.total_fee, s.paid_amount):
        if v != v.quantize(Decimal("0.01")) or abs(v) >= Decimal("10000000000"):
            p.append("amount not DECIMAL(12,2)")
    if len(s.email) > 254 or not _EMAIL_OK.match(s.email) or " " in s.email or not s.email.endswith("@" + EMAIL_DOMAIN):
        p.append("email invalid")
    return p


def plan_students(existing_count: int, existing_generated_ids: Iterable[str], today: date, target: int = TARGET) -> list[GeneratedStudent]:
    """The rows to insert so that the table reaches `target`. Existing IDs are skipped, never rewritten."""
    if not 1 <= target <= MAX_TARGET:
        raise ValueError(f"target must be between 1 and {MAX_TARGET}")
    need = target - existing_count
    taken = set(existing_generated_ids)
    out: list[GeneratedStudent] = []
    index = 0
    while len(out) < need:
        index += 1
        if student_id_for(index) in taken:
            continue
        out.append(generate_student(index, today))
    return out


# ---- store (database access) -----------------------------------------------------------------
class SeedStore(Protocol):
    def count_students(self) -> int: ...
    def generated_ids(self) -> set[str]: ...
    def insert_students(self, students: list[GeneratedStudent]) -> int: ...
    def summary(self, today: date) -> dict: ...


SQL_COUNT = "SELECT COUNT(*) FROM dbo.Students"
SQL_GENERATED_IDS = "SELECT StudentID FROM dbo.Students WHERE StudentID LIKE ?"
SQL_SUMMARY = (
    "SELECT COUNT(*), SUM(CASE WHEN StudentID LIKE ? THEN 1 ELSE 0 END), "
    "SUM(CASE WHEN PaidAmount >= TotalFee THEN 1 ELSE 0 END), "
    "SUM(CASE WHEN PaidAmount < TotalFee AND DueDate < ? THEN 1 ELSE 0 END), "
    "SUM(CASE WHEN PaidAmount < TotalFee AND DueDate >= ? THEN 1 ELSE 0 END) FROM dbo.Students"
)
_INSERT_HEAD = "INSERT INTO dbo.Students (StudentID, Name, Course, TotalFee, PaidAmount, DueDate, Email, EntraObjectId) "


def build_insert_sql(rows: int) -> str:
    """Parameterized multi-row INSERT that skips IDs that already exist (never updates anything)."""
    values = ", ".join(["(?, ?, ?, ?, ?, ?, ?)"] * rows)
    return (_INSERT_HEAD +
            "SELECT v.StudentID, v.Name, v.Course, v.TotalFee, v.PaidAmount, v.DueDate, v.Email, NULL "
            f"FROM (VALUES {values}) AS v (StudentID, Name, Course, TotalFee, PaidAmount, DueDate, Email) "
            "WHERE NOT EXISTS (SELECT 1 FROM dbo.Students s WHERE s.StudentID = v.StudentID)")


class SqlSeedStore:
    def __init__(self, connection_string: str, connect: Optional[Callable[[str], object]] = None):
        self._repo = SqlFeeRepository(connection_string, connect=connect)

    def _read_one(self, sql: str, params: tuple = ()):
        conn = self._repo._open()
        try:
            cur = conn.cursor()
            cur.execute(sql, params)
            return cur.fetchone()
        finally:
            conn.close()

    def count_students(self) -> int:
        return int(self._read_one(SQL_COUNT)[0])

    def generated_ids(self) -> set[str]:
        conn = self._repo._open()
        try:
            cur = conn.cursor()
            cur.execute(SQL_GENERATED_IDS, (ID_PREFIX + "%",))
            return {r[0] for r in cur.fetchall()}
        finally:
            conn.close()

    def insert_students(self, students: list[GeneratedStudent]) -> int:
        conn = self._repo._open()
        inserted = 0
        try:
            cur = conn.cursor()
            try:
                for i in range(0, len(students), BATCH_ROWS):
                    chunk = students[i:i + BATCH_ROWS]
                    params = [v for s in chunk for v in s.as_row()]
                    cur.execute(build_insert_sql(len(chunk)), params)
                    inserted += max(cur.rowcount, 0)
                conn.commit()                      # all-or-nothing
            except Exception:
                conn.rollback()
                raise
            return inserted
        finally:
            conn.close()

    def summary(self, today: date) -> dict:
        r = self._read_one(SQL_SUMMARY, (ID_PREFIX + "%", today, today))
        return {"total": int(r[0]), "generated": int(r[1] or 0), "paid": int(r[2] or 0),
                "overdue": int(r[3] or 0), "partially_paid": int(r[4] or 0)}


# ---- workflow ----------------------------------------------------------------------------------
def run(store: SeedStore, execute: bool, today: date, target: int = TARGET, say: Callable[[str], None] = print) -> int:
    """Returns the number of rows inserted (0 in dry-run). Raises on invalid generated data before any write."""
    count = store.count_students()
    plan = plan_students(count, store.generated_ids(), today, target)
    bad = [(s.student_id, validate_student(s)) for s in plan if validate_student(s)]
    if bad:
        raise ValueError(f"{len(bad)} generated records failed validation (first: {bad[0][0]}); nothing written")
    say(f"Students currently in the database: {count}; target: {target}")
    say(f"Records to insert: {len(plan)}" + (f" ({plan[0].student_id} .. {plan[-1].student_id})" if plan else ""))
    if not plan:
        say("Nothing to do: the target is already met (running again is safe).")
        return 0
    if not execute:
        say("DRY-RUN: nothing was written. Add --execute to insert (needs explicit approval for the Azure database).")
        return 0
    inserted = store.insert_students(plan)
    say(f"Inserted: {inserted}. Verify with --verify or the count query in db/verify_student_count.sql.")
    return inserted


def verify(store: SeedStore, today: date, target: int = TARGET, say: Callable[[str], None] = print) -> bool:
    s = store.summary(today)
    say(f"Total students: {s['total']} (generated {ID_PREFIX}*: {s['generated']})")
    say(f"Status mix (India date {today.isoformat()}): Paid {s['paid']}, Overdue {s['overdue']}, Partially Paid {s['partially_paid']}")
    ok = s["total"] >= target
    say(f"{'PASS' if ok else 'FAIL'}  at least {target} student records: {s['total']}")
    return ok


class _OfflineStore:
    """For --assume-existing: plans without touching any database. Cannot insert or verify."""
    def __init__(self, count: int): self._count = count
    def count_students(self) -> int: return self._count
    def generated_ids(self) -> set[str]: return set()
    def insert_students(self, students): raise RuntimeError("offline plan cannot insert")
    def summary(self, today): raise RuntimeError("offline plan cannot verify")


def main(argv=None, store_factory: Optional[Callable[[str], SeedStore]] = None) -> int:
    ap = argparse.ArgumentParser(description="Seed fictional students up to a total of 5,000 (dry-run by default).")
    ap.add_argument("--secrets", type=Path, help="key=value file with server/login/password (never displayed)")
    ap.add_argument("--assume-existing", type=int, help="offline plan only: pretend this many students exist; no database")
    ap.add_argument("--execute", action="store_true", help="really insert (default is dry-run)")
    ap.add_argument("--verify", action="store_true", help="read-only: print the student count and status mix")
    ap.add_argument("--target", type=int, default=TARGET)
    args = ap.parse_args(argv)
    today = today_ist()
    try:
        if args.assume_existing is not None:
            if args.execute or args.verify or args.secrets:
                print("FAIL  --assume-existing is an offline plan and cannot be combined with --execute/--verify/--secrets")
                return 2
            run(_OfflineStore(args.assume_existing), False, today, args.target)
            return 0
        if not args.secrets:
            print("FAIL  --secrets is required (or use --assume-existing N for an offline plan); nothing was done")
            return 2
        cs = build_connection_string(read_secrets(args.secrets))
        store = (store_factory or SqlSeedStore)(cs)
        if args.verify:
            return 0 if verify(store, today, args.target) else 1
        run(store, args.execute, today, args.target)
        return 0
    except Exception as exc:  # noqa: BLE001 - never echo driver text (could contain server/user names)
        print(f"FAIL  {safe_error(exc)}" if not isinstance(exc, ValueError) else f"FAIL  {exc}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
