"""Overdue-fee reminders: DB access (parameterized SQL only), email building/sending, and the per-student flow.

Flow per student: claim a ReminderLog row (Pending) -> send email -> mark Sent. On a send failure the row is
marked Failed (so a retry can claim it again) and the error is re-raised for the Durable retry policy.
ReminderLog has UNIQUE (StudentID, DueDateSnapshot), so one reminder is sent per student per due-date cycle.
"""
from __future__ import annotations

import smtplib
import ssl
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from email.message import EmailMessage
from typing import Callable, Mapping

from fee_api.repository import SqlFeeRepository

BATCH_SIZE = 200  # per run; a daily run drains a larger backlog over several days (keeps one run small)

SQL_OVERDUE = (
    "SELECT TOP (?) s.StudentID, s.Name, s.Email, s.TotalFee, s.PaidAmount, s.DueDate "
    "FROM dbo.Students s "
    "WHERE s.PaidAmount < s.TotalFee AND s.DueDate < ? AND s.Email IS NOT NULL "
    "AND NOT EXISTS (SELECT 1 FROM dbo.ReminderLog r WHERE r.StudentID = s.StudentID "
    "AND r.DueDateSnapshot = s.DueDate AND r.Status <> 'Failed') "
    "ORDER BY s.DueDate, s.StudentID"
)
# retry of a previously failed send for the same cycle
SQL_RECLAIM = (
    "UPDATE dbo.ReminderLog SET Status = 'Pending', ReminderDate = ? "
    "WHERE StudentID = ? AND DueDateSnapshot = ? AND Status = 'Failed'"
)
SQL_CLAIM = (
    "INSERT INTO dbo.ReminderLog (StudentID, DueDateSnapshot, ReminderDate, Status) "
    "SELECT ?, ?, ?, 'Pending' WHERE NOT EXISTS "
    "(SELECT 1 FROM dbo.ReminderLog WHERE StudentID = ? AND DueDateSnapshot = ?)"
)
SQL_MARK_SENT = (
    "UPDATE dbo.ReminderLog SET Status = 'Sent', SentAt = SYSUTCDATETIME() "
    "WHERE StudentID = ? AND DueDateSnapshot = ? AND Status = 'Pending'"
)
SQL_MARK_FAILED = (
    "UPDATE dbo.ReminderLog SET Status = 'Failed', SentAt = NULL "
    "WHERE StudentID = ? AND DueDateSnapshot = ? AND Status = 'Pending'"
)


def batch_limit(env: Mapping[str, str]) -> int:
    """REMINDER_BATCH_LIMIT: how many students one run may remind. Missing/invalid/out of range -> BATCH_SIZE (200)."""
    try:
        value = int(str(env.get("REMINDER_BATCH_LIMIT", "")).strip())
    except ValueError:
        return BATCH_SIZE
    return value if 1 <= value <= BATCH_SIZE else BATCH_SIZE


def timer_enabled(env: Mapping[str, str]) -> bool:
    """The daily timer only starts a run when REMINDER_TIMER_ENABLED is exactly 'true' (safe default: off)."""
    return str(env.get("REMINDER_TIMER_ENABLED", "")).strip().lower() == "true"


class MailConfigError(Exception):
    pass


@dataclass(frozen=True)
class OverdueStudent:
    student_id: str
    name: str
    email: str
    total_fee: Decimal
    paid_amount: Decimal
    due_date: date

    def to_dict(self) -> dict:  # JSON-safe, for Durable activity inputs
        return {"student_id": self.student_id, "name": self.name, "email": self.email,
                "total_fee": str(self.total_fee), "paid_amount": str(self.paid_amount), "due_date": self.due_date.isoformat()}

    @staticmethod
    def from_dict(d: Mapping) -> "OverdueStudent":
        return OverdueStudent(d["student_id"], d["name"], d["email"], Decimal(d["total_fee"]), Decimal(d["paid_amount"]),
                              date.fromisoformat(d["due_date"]))


class SqlReminderRepository(SqlFeeRepository):
    """Reuses the fee repository's connection handling (auto-pause retry)."""

    def get_overdue_unreminded(self, today: date, limit: int = BATCH_SIZE) -> list[OverdueStudent]:
        conn = self._open()
        try:
            cur = conn.cursor()
            cur.execute(SQL_OVERDUE, (limit, today))
            return [OverdueStudent(r[0], r[1], r[2], Decimal(r[3]), Decimal(r[4]), r[5]) for r in cur.fetchall()]
        finally:
            conn.close()

    def claim(self, student_id: str, due_date: date, today: date) -> bool:
        """True if this caller now owns the (student, due date) reminder; False if already Pending/Sent elsewhere."""
        conn = self._open()
        try:
            cur = conn.cursor()
            try:
                cur.execute(SQL_RECLAIM, (today, student_id, due_date))
                claimed = cur.rowcount == 1
                if not claimed:
                    cur.execute(SQL_CLAIM, (student_id, due_date, today, student_id, due_date))
                    claimed = cur.rowcount == 1
                conn.commit()
                return claimed
            except Exception as exc:
                conn.rollback()
                if type(exc).__name__ == "IntegrityError":  # lost a race to another worker
                    return False
                raise
        finally:
            conn.close()

    def _set(self, sql: str, student_id: str, due_date: date) -> None:
        conn = self._open()
        try:
            conn.cursor().execute(sql, (student_id, due_date))
            conn.commit()
        finally:
            conn.close()

    def mark_sent(self, student_id: str, due_date: date) -> None:
        self._set(SQL_MARK_SENT, student_id, due_date)

    def mark_failed(self, student_id: str, due_date: date) -> None:
        self._set(SQL_MARK_FAILED, student_id, due_date)


# ---- email --------------------------------------------------------------------------------------
@dataclass(frozen=True)
class MailSettings:
    host: str
    port: int
    user: str
    password: str
    sender: str
    test_recipient: str | None  # if set, every reminder goes here (demo safety; seed emails are fictional)


def load_mail_settings(env: Mapping[str, str]) -> MailSettings:
    missing = [k for k in ("SMTP_HOST", "SMTP_USER", "SMTP_PASSWORD", "SMTP_FROM") if not env.get(k)]
    if missing:
        raise MailConfigError("Missing mail settings: " + ", ".join(missing))
    return MailSettings(env["SMTP_HOST"], int(env.get("SMTP_PORT") or 587), env["SMTP_USER"], env["SMTP_PASSWORD"],
                        env["SMTP_FROM"], env.get("REMINDER_TEST_RECIPIENT") or None)


def build_message(student: OverdueStudent, settings: MailSettings) -> EmailMessage:
    msg = EmailMessage()
    msg["Subject"] = "Fee payment reminder"  # static: no user data in headers
    msg["From"] = settings.sender
    msg["To"] = settings.test_recipient or student.email
    due = student.total_fee - student.paid_amount
    msg.set_content(
        f"Dear {student.name},\n\n"
        f"Your fee payment is overdue. Outstanding amount: {due} "
        f"(total {student.total_fee}, paid {student.paid_amount}). The due date was {student.due_date.isoformat()}.\n\n"
        "Please pay at the earliest. If you have already paid, please ignore this message.\n\n"
        "Fee Office"
    )
    return msg


def send_smtp(msg: EmailMessage, settings: MailSettings, smtp_factory: Callable = smtplib.SMTP) -> None:
    """STARTTLS SMTP (works for Outlook.com and SendGrid SMTP). Raises on any failure so the caller can retry."""
    with smtp_factory(settings.host, settings.port, timeout=30) as smtp:
        smtp.starttls(context=ssl.create_default_context())
        smtp.login(settings.user, settings.password)
        smtp.send_message(msg)


# ---- per-student flow ---------------------------------------------------------------------------
def send_reminder(repo, student: OverdueStudent, today: date, send: Callable[[OverdueStudent], None]) -> str:
    """Returns 'sent' or 'skipped' (already handled). Raises if sending fails (row left as Failed for the retry)."""
    if not repo.claim(student.student_id, student.due_date, today):
        return "skipped"
    try:
        send(student)
    except Exception:
        repo.mark_failed(student.student_id, student.due_date)
        raise
    repo.mark_sent(student.student_id, student.due_date)
    return "sent"
