"""Durable Functions reminder workflow (assignment Task 2): timer -> orchestrator -> activities.

timer (daily 09:00 IST) -> orchestrator -> get_overdue_students (SQL) -> send_reminder per student (email + ReminderLog)
Each activity call uses a retry policy (3 attempts, exponential back-off); a student that still fails is counted and
the run continues. Logic lives in fee_api/reminders.py.
"""
import logging
import os

import azure.durable_functions as df

from fee_api.reminders import (OverdueStudent, SqlReminderRepository, batch_limit, build_message, load_mail_settings,
                               send_reminder, send_smtp, timer_enabled)
from fee_api.status import today_ist

bp = df.Blueprint()


def _repo() -> SqlReminderRepository:
    return SqlReminderRepository(os.environ["SQL_CONNECTION_STRING"])


@bp.timer_trigger(arg_name="timer", schedule="0 30 3 * * *", run_on_startup=False)  # 03:30 UTC = 09:00 IST
@bp.durable_client_input(client_name="client")
async def reminder_timer(timer, client):
    if not timer_enabled(os.environ):  # safe default: automatic runs are off until REMINDER_TIMER_ENABLED=true
        logging.info("Reminder timer fired but REMINDER_TIMER_ENABLED is not 'true'; no run started")
        return
    instance_id = await client.start_new("reminder_orchestrator")
    logging.info("Reminder run started: %s", instance_id)


@bp.orchestration_trigger(context_name="context")
def reminder_orchestrator(context: df.DurableOrchestrationContext):
    retry = df.RetryOptions(first_retry_interval_in_milliseconds=5000, max_number_of_attempts=3)
    retry.backoff_coefficient = 2.0
    batch = yield context.call_activity_with_retry("get_overdue_students", retry, None)
    summary = {"found": len(batch["students"]), "sent": 0, "skipped": 0, "failed": 0}
    for student in batch["students"]:  # sequential: simple, and one failure never stops the run
        try:
            outcome = yield context.call_activity_with_retry("send_reminder_activity", retry, {"student": student, "today": batch["today"]})
            summary[outcome] += 1
        except Exception:
            summary["failed"] += 1
    return summary


@bp.activity_trigger(input_name="payload")
def get_overdue_students(payload):
    today = today_ist()
    students = _repo().get_overdue_unreminded(today, batch_limit(os.environ))
    return {"today": today.isoformat(), "students": [s.to_dict() for s in students]}


@bp.activity_trigger(input_name="payload")
def send_reminder_activity(payload):
    from datetime import date

    student = OverdueStudent.from_dict(payload["student"])
    settings = load_mail_settings(os.environ)
    return send_reminder(_repo(), student, date.fromisoformat(payload["today"]),
                         lambda s: send_smtp(build_message(s, settings), settings))
