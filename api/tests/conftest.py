import time
import uuid
from datetime import date
from decimal import Decimal

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from fee_api.auth import TokenValidator
from fee_api.handlers import FeeService
from fee_api.repository import ConstraintViolation, StudentFee

AUD = "api://fee-api-test"
ISS = "https://login.microsoftonline.com/test-tenant/v2.0"
TODAY = date(2026, 12, 3)

_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
_OTHER_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)


def make_token(oid=None, roles=("Student",), aud=AUD, iss=ISS, exp_delta=3600, key=None, alg="RS256", extra=None, drop=()):
    claims = {"oid": oid or str(uuid.uuid4()), "roles": list(roles) if roles is not None else None,
              "aud": aud, "iss": iss, "exp": int(time.time()) + exp_delta, "iat": int(time.time()) - 5,
              "scp": "access_as_user"}
    claims.update(extra or {})
    for k in drop:
        claims.pop(k, None)
    claims = {k: v for k, v in claims.items() if v is not None}
    return jwt.encode(claims, key or _KEY, algorithm=alg)


def bearer(token):
    return f"Bearer {token}"


@pytest.fixture
def validator():
    return TokenValidator(AUD, ISS, lambda token: _KEY.public_key())


OTHER_KEY = _OTHER_KEY
PUBLIC_KEY = _KEY.public_key()

STUDENT_OID = "11111111-1111-1111-1111-111111111111"
STUDENT2_OID = "22222222-2222-2222-2222-222222222222"
ADMIN_OID = "99999999-9999-9999-9999-999999999999"


class FakeRepo:
    def __init__(self):
        self.students = {
            "S001": StudentFee("S001", "Aarav Mehta", "B.Sc CS", Decimal("85000.00"), Decimal("85000.00"), date(2026, 10, 4)),
            "S010": StudentFee("S010", "Meher Singh", "B.Sc CS", Decimal("85000.00"), Decimal("40000.00"), date(2026, 11, 30)),
            "S022": StudentFee("S022", "Pari Desai", "M.Sc DS", Decimal("120000.00"), Decimal("0.00"), date(2026, 12, 3)),
        }
        self.oids = {STUDENT_OID: "S010", STUDENT2_OID: "S001"}
        self.update_calls = []
        self.fail_with = None
        self.stale = False

    def _maybe_fail(self):
        if self.fail_with:
            raise self.fail_with

    def get_by_student_id(self, student_id):
        self._maybe_fail()
        return self.students.get(student_id)

    def get_by_entra_oid(self, oid):
        self._maybe_fail()
        sid = self.oids.get(oid)
        return self.students.get(sid) if sid else None

    def update_fee(self, student_id, paid_amount, due_date, expected_total_fee):
        self._maybe_fail()
        self.update_calls.append((student_id, paid_amount, due_date, expected_total_fee))
        if self.stale:
            return None
        cur = self.students[student_id]
        new = StudentFee(cur.student_id, cur.name, cur.course, cur.total_fee, paid_amount, due_date)
        self.students[student_id] = new
        return new


@pytest.fixture
def repo():
    return FakeRepo()


@pytest.fixture
def service(validator, repo):
    return FeeService(validator, repo, today_fn=lambda: TODAY)


@pytest.fixture(autouse=True)
def _block_network(monkeypatch):
    """Safety net: any attempt to open a network connection during a unit test fails the test."""
    import socket

    def _no_connect(self, *args, **kwargs):
        raise AssertionError("network access attempted during a unit test")

    monkeypatch.setattr(socket.socket, "connect", _no_connect)
    monkeypatch.setattr(socket.socket, "connect_ex", _no_connect)
