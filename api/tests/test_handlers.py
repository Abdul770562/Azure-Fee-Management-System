import json
from decimal import Decimal

import pytest

from fee_api.repository import ConstraintViolation, DatabaseUnavailable
from tests.conftest import ADMIN_OID, STUDENT2_OID, STUDENT_OID, bearer, make_token


def student(oid=STUDENT_OID):
    return bearer(make_token(oid=oid, roles=("Student",)))


def admin():
    return bearer(make_token(oid=ADMIN_OID, roles=("Administrator",)))


# ---------------- student: /students/me/fee ----------------
def test_student_sees_only_own_record(service):
    r = service.get_my_fee(student(STUDENT_OID))
    assert r.status == 200 and r.body["studentId"] == "S010"
    assert r.body["status"] == "Overdue" and r.body["balance"] == 45000.0
    r2 = service.get_my_fee(student(STUDENT2_OID))
    assert r2.body["studentId"] == "S001" and r2.body["status"] == "Paid"


def test_student_response_excludes_private_fields(service):
    body = service.get_my_fee(student()).body
    assert set(body) == {"studentId", "name", "course", "totalFee", "paidAmount", "balance", "dueDate", "status", "asOf"}


def test_unmapped_student_forbidden(service):
    r = service.get_my_fee(bearer(make_token(oid="33333333-3333-3333-3333-333333333333", roles=("Student",))))
    assert r.status == 403


def test_my_fee_requires_student_role(service):
    assert service.get_my_fee(admin()).status == 403                      # admin role alone is not a student
    assert service.get_my_fee(bearer(make_token(roles=()))).status == 403  # no roles


@pytest.mark.parametrize("hdr", [None, "", "Bearer garbage", "Basic abc"])
def test_unauthenticated_rejected(service, hdr):
    r = service.get_my_fee(hdr)
    assert r.status == 401 and r.headers.get("WWW-Authenticate") == "Bearer"


def test_expired_token_401(service):
    assert service.get_my_fee(bearer(make_token(oid=STUDENT_OID, exp_delta=-3600))).status == 401


# ---------------- admin: lookup ----------------
def test_admin_lookup(service):
    r = service.get_student_fee(admin(), "S022")
    assert r.status == 200 and r.body["status"] == "Partially Paid" and r.body["dueDate"] == "2026-12-03"


def test_admin_lookup_not_found(service):
    assert service.get_student_fee(admin(), "S999").status == 404


@pytest.mark.parametrize("sid", ["S001;DROP", "", "X" * 30, None])
def test_admin_lookup_invalid_id(service, repo, sid):
    assert service.get_student_fee(admin(), sid).status == 400


def test_student_cannot_use_admin_lookup(service):
    assert service.get_student_fee(student(), "S001").status == 403   # IDOR attempt: student asks for another student


def test_admin_lookup_unauthenticated(service):
    assert service.get_student_fee(None, "S001").status == 401


# ---------------- admin: update ----------------
def test_admin_update_paid_amount_changes_status(service, repo):
    r = service.update_student_fee(admin(), "S010", b'{"PaidAmount": 85000}')
    assert r.status == 200 and r.body["status"] == "Paid" and r.body["balance"] == 0.0
    assert repo.update_calls == [("S010", Decimal("85000.00"), repo.students["S010"].due_date, Decimal("85000.00"))]


def test_admin_update_due_date_only_keeps_paid(service, repo):
    r = service.update_student_fee(admin(), "S010", '{"DueDate": "2027-02-01"}')
    assert r.status == 200 and r.body["dueDate"] == "2027-02-01" and r.body["paidAmount"] == 40000.0
    assert r.body["status"] == "Partially Paid"


def test_update_cannot_exceed_total_fee(service, repo):
    r = service.update_student_fee(admin(), "S010", b'{"PaidAmount": 85000.01}')
    assert r.status == 400 and repo.update_calls == []


@pytest.mark.parametrize("body", [b'{"TotalFee": 1}', b'{"StudentID": "S999"}', b'{"Email": "a@b.com"}', b'{"PaidAmount": 1, "roles": ["Administrator"]}',
                                  b'{}', b'nope', b'{"PaidAmount": -5}'])
def test_invalid_update_bodies_never_reach_repo(service, repo, body):
    assert service.update_student_fee(admin(), "S010", body).status == 400
    assert repo.update_calls == []


def test_update_not_found(service, repo):
    assert service.update_student_fee(admin(), "S999", b'{"PaidAmount": 1}').status == 404
    assert repo.update_calls == []


def test_student_cannot_update_even_own_record(service, repo):
    r = service.update_student_fee(student(STUDENT_OID), "S010", b'{"PaidAmount": 85000}')
    assert r.status == 403 and repo.update_calls == []


def test_roles_or_oid_in_body_do_not_grant_access(service, repo):
    r = service.update_student_fee(student(), "S010", b'{"PaidAmount": 1, "roles": ["Administrator"], "oid": "x"}')
    assert r.status == 403 and repo.update_calls == []


def test_update_unauthenticated(service, repo):
    assert service.update_student_fee(None, "S010", b'{"PaidAmount": 1}').status == 401
    assert repo.update_calls == []


def test_update_stale_total_fee_conflict(service, repo):
    repo.stale = True
    assert service.update_student_fee(admin(), "S010", b'{"PaidAmount": 1000}').status == 409


# ---------------- failure mapping (no leaks) ----------------
def test_db_unavailable_503_with_retry_after(service, repo):
    repo.fail_with = DatabaseUnavailable("x")
    r = service.get_student_fee(admin(), "S001")
    assert r.status == 503 and "Retry-After" in r.headers


def test_constraint_violation_409(service, repo):
    repo.fail_with = ConstraintViolation("x")
    assert service.update_student_fee(admin(), "S010", b'{"PaidAmount": 1000}').status == 409


def test_unexpected_error_is_generic_500(service, repo):
    repo.fail_with = RuntimeError("Server=secret.database.windows.net;Pwd=hunter2")
    r = service.get_student_fee(admin(), "S001")
    assert r.status == 500 and "hunter2" not in json.dumps(r.body) and "secret" not in json.dumps(r.body)
