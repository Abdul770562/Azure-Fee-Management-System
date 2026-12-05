"""Phase 6: authentication / authorization / endpoint behavior with MOCKED tokens and a MOCKED repository.
No network, no Azure, no real tenant: keys are generated in-process; the repository is a spy."""
import json
import re
import time
import uuid
from datetime import date
from decimal import Decimal

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import ec, rsa

from fee_api.auth import AuthError, AuthUnavailableError, TokenValidator
from fee_api.handlers import FeeService
from fee_api.repository import StudentFee
from tests.conftest import (ADMIN_OID, AUD, ISS, OTHER_KEY, PUBLIC_KEY, STUDENT2_OID, STUDENT_OID, TODAY, bearer, make_token)

GUID = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")


class SpyRepo:
    """Mock database layer: records every call and can be told to explode if touched."""
    def __init__(self, forbid=False):
        self.calls = []
        self.forbid = forbid
        self.rows = {"S010": StudentFee("S010", "Meher Singh", "B.Sc CS", Decimal("85000.00"), Decimal("40000.00"), date(2026, 11, 30)),
                     "S001": StudentFee("S001", "Aarav Mehta", "B.Sc CS", Decimal("85000.00"), Decimal("85000.00"), date(2026, 10, 4))}
        self.by_oid = {STUDENT_OID: "S010", STUDENT2_OID: "S001"}

    def _hit(self, name, *a):
        self.calls.append((name,) + a)
        if self.forbid:
            raise AssertionError(f"database function {name} must not be called")

    def get_by_student_id(self, sid):
        self._hit("get_by_student_id", sid); return self.rows.get(sid)

    def get_by_entra_oid(self, oid):
        self._hit("get_by_entra_oid", oid); sid = self.by_oid.get(oid); return self.rows.get(sid) if sid else None

    def update_fee(self, sid, paid, due, total):
        self._hit("update_fee", sid, paid, due, total)
        r = self.rows[sid]; self.rows[sid] = StudentFee(sid, r.name, r.course, r.total_fee, paid, due); return self.rows[sid]


def svc(repo, validator=None):
    v = validator or TokenValidator(AUD, ISS, lambda t: PUBLIC_KEY)
    return FeeService(v, repo, today_fn=lambda: TODAY)


def S(oid=STUDENT_OID): return bearer(make_token(oid=oid, roles=("Student",)))
def A(): return bearer(make_token(oid=ADMIN_OID, roles=("Administrator",)))


# ======================= token validation =======================
def test_valid_student_and_admin_tokens():
    v = TokenValidator(AUD, ISS, lambda t: PUBLIC_KEY)
    assert v.validate(make_token(oid=STUDENT_OID, roles=("Student",))).roles == frozenset({"Student"})
    assert v.validate(make_token(oid=ADMIN_OID, roles=("Administrator",))).roles == frozenset({"Administrator"})


def test_oid_is_normalised_to_lowercase():
    v = TokenValidator(AUD, ISS, lambda t: PUBLIC_KEY)
    assert v.validate(make_token(oid=STUDENT_OID.upper().replace("1", "A"))).oid == STUDENT_OID.replace("1", "a")


def test_not_yet_valid_token_rejected():
    v = TokenValidator(AUD, ISS, lambda t: PUBLIC_KEY)
    with pytest.raises(AuthError):
        v.validate(make_token(extra={"nbf": int(time.time()) + 3600}))


_EC = ec.generate_private_key(ec.SECP256R1())
_RSA2 = rsa.generate_private_key(public_exponent=65537, key_size=2048)


def _claims():
    return {"oid": str(uuid.uuid4()), "roles": ["Administrator"], "aud": AUD, "iss": ISS, "exp": int(time.time()) + 600}


@pytest.mark.parametrize("alg,key", [
    ("RS384", _RSA2), ("RS512", _RSA2), ("PS256", _RSA2), ("ES256", _EC),
    ("HS256", "a-test-shared-secret-of-adequate-length-0123456789-0123456789-0123456789-xyz"), ("HS512", "a-test-shared-secret-of-adequate-length-0123456789-0123456789-0123456789-xyz"),
])
def test_non_rs256_algorithms_rejected(alg, key):
    """Even when the key resolver would return a matching key, only RS256 is accepted."""
    tok = jwt.encode(_claims(), key, algorithm=alg)
    resolvers = {"RS384": _RSA2.public_key(), "RS512": _RSA2.public_key(), "PS256": _RSA2.public_key(), "ES256": _EC.public_key()}
    v = TokenValidator(AUD, ISS, lambda t: resolvers.get(alg, "a-test-shared-secret-of-adequate-length-0123456789-0123456789-0123456789-xyz"))
    with pytest.raises(AuthError):
        v.validate(tok)


def test_unsigned_alg_none_rejected():
    tok = jwt.encode(_claims(), key=None, algorithm="none")
    with pytest.raises(AuthError):
        TokenValidator(AUD, ISS, lambda t: PUBLIC_KEY).validate(tok)


def test_signing_key_fetch_failure_is_503_not_401():
    """Defect found in review: an unreachable key endpoint used to look like 'bad token' (401)."""
    def resolver(t):
        raise jwt.exceptions.PyJWKClientConnectionError("mocked: jwks endpoint unreachable")
    v = TokenValidator(AUD, ISS, resolver)
    with pytest.raises(AuthUnavailableError):
        v.validate(make_token())
    r = svc(SpyRepo(forbid=True), v).get_my_fee(S())
    assert r.status == 503 and "Retry-After" in r.headers


def test_unknown_kid_or_resolver_error_is_401():
    def resolver(t):
        raise jwt.exceptions.PyJWKClientError("mocked: kid not found")
    r = svc(SpyRepo(forbid=True), TokenValidator(AUD, ISS, resolver)).get_my_fee(S())
    assert r.status == 401


# ======================= no DB access when request is rejected =======================
BAD_HEADERS = [None, "", "Bearer", "Bearer garbage", "Basic abc",
               bearer(make_token(exp_delta=-600)), bearer(make_token(aud="api://other")), bearer(make_token(iss="https://evil/v2.0")),
               bearer(make_token(key=OTHER_KEY)), bearer(make_token(drop=("oid",)))]


@pytest.mark.parametrize("hdr", BAD_HEADERS)
def test_unauthenticated_requests_never_touch_database(hdr):
    repo = SpyRepo(forbid=True)
    s = svc(repo)
    assert s.get_my_fee(hdr).status == 401
    assert s.get_student_fee(hdr, "S010").status == 401
    assert s.update_student_fee(hdr, "S010", b'{"PaidAmount": 1}').status == 401
    assert repo.calls == []


@pytest.mark.parametrize("roles", [(), ("student",), ("STUDENT",), ("administrator",), ("Admin",), ("Reader",), (" Administrator",)])
def test_missing_or_incorrect_role_never_touches_database(roles):
    repo = SpyRepo(forbid=True)
    s = svc(repo)
    tok = bearer(make_token(roles=roles))
    assert s.get_my_fee(tok).status == 403
    assert s.get_student_fee(tok, "S010").status == 403
    assert s.update_student_fee(tok, "S010", b'{"PaidAmount": 1}').status == 403
    assert repo.calls == []


def test_roles_claim_wrong_type_is_forbidden():
    repo = SpyRepo(forbid=True)
    tok = bearer(make_token(roles=None, extra={"roles": "Administrator"}))  # string, not list
    assert svc(repo).get_student_fee(tok, "S010").status == 403
    assert repo.calls == []


def test_scope_claim_does_not_grant_roles():
    repo = SpyRepo(forbid=True)
    tok = bearer(make_token(roles=None, extra={"scp": "access_as_user Administrator Student"}))  # valid scope, scopes named like roles
    assert svc(repo).get_student_fee(tok, "S010").status == 403
    assert repo.calls == []


def test_student_blocked_from_admin_endpoints_without_db_access():
    repo = SpyRepo(forbid=True)
    s = svc(repo)
    assert s.get_student_fee(S(), "S001").status == 403          # IDOR attempt
    assert s.update_student_fee(S(), "S010", b'{"PaidAmount": 85000}').status == 403
    assert repo.calls == []


def test_invalid_input_from_admin_never_touches_database():
    repo = SpyRepo(forbid=True)
    s = svc(repo)
    assert s.get_student_fee(A(), "S1;DROP TABLE Students").status == 400
    for body in (b'{"TotalFee": 1}', b'{"StudentID": "S9"}', b'{}', b'bad', b'{"PaidAmount": -1}'):
        assert s.update_student_fee(A(), "S010", body).status == 400
    assert s.update_student_fee(A(), "bad id", b'{"PaidAmount": 1}').status == 400
    assert repo.calls == []


# ======================= authorization rules =======================
def test_student_me_returns_only_own_record():
    repo = SpyRepo()
    s = svc(repo)
    assert s.get_my_fee(S(STUDENT_OID)).body["studentId"] == "S010"
    assert s.get_my_fee(S(STUDENT2_OID)).body["studentId"] == "S001"
    assert [c[0] for c in repo.calls] == ["get_by_entra_oid", "get_by_entra_oid"]       # looked up by token oid only
    assert repo.calls[0][1] == STUDENT_OID


def test_administrator_cannot_use_student_me_endpoint():
    """Design (architecture.md section 7): /me requires the Student role; admin role alone is rejected."""
    repo = SpyRepo(forbid=True)
    assert svc(repo).get_my_fee(A()).status == 403 and repo.calls == []


def test_token_with_both_roles_may_use_both_sets_of_endpoints():
    both = bearer(make_token(oid=STUDENT_OID, roles=("Student", "Administrator")))
    s = svc(SpyRepo())
    assert s.get_my_fee(both).status == 200 and s.get_student_fee(both, "S001").status == 200


def test_administrator_lookup_and_update():
    repo = SpyRepo()
    s = svc(repo)
    assert s.get_student_fee(A(), "S010").body["status"] == "Overdue"
    r = s.update_student_fee(A(), "S010", b'{"PaidAmount": 85000, "DueDate": "2027-01-31"}')
    assert r.status == 200 and r.body["status"] == "Paid" and r.body["dueDate"] == "2027-01-31"


@pytest.mark.parametrize("field", ["StudentID", "TotalFee", "Name", "Course", "Email", "EntraObjectId", "AdminID", "Role", "roles", "oid"])
def test_forbidden_update_fields_rejected_and_not_applied(field):
    repo = SpyRepo()
    r = svc(repo).update_student_fee(A(), "S010", json.dumps({field: "x", "PaidAmount": 1000}).encode())
    assert r.status == 400 and not any(c[0] == "update_fee" for c in repo.calls)


def test_student_supplied_identity_in_body_or_route_is_ignored():
    repo = SpyRepo(forbid=True)
    r = svc(repo).update_student_fee(S(), "S010", b'{"PaidAmount": 1, "StudentID": "S010", "roles": ["Administrator"], "oid": "%s"}' % ADMIN_OID.encode())
    assert r.status == 403 and repo.calls == []


# ======================= status codes =======================
def test_404_400_409_503_codes():
    from fee_api.repository import ConstraintViolation, DatabaseUnavailable
    repo = SpyRepo(); s = svc(repo)
    assert s.get_student_fee(A(), "S404").status == 404
    assert s.update_student_fee(A(), "S404", b'{"PaidAmount": 1}').status == 404
    assert s.update_student_fee(A(), "S010", b'{"PaidAmount": 85000.01}').status == 400     # exceeds TotalFee
    repo.update_fee = lambda *a: (_ for _ in ()).throw(ConstraintViolation("x"))
    assert s.update_student_fee(A(), "S010", b'{"PaidAmount": 1000}').status == 409
    repo.update_fee = lambda *a: None                                                         # optimistic-concurrency miss
    assert s.update_student_fee(A(), "S010", b'{"PaidAmount": 1000}').status == 409
    repo.get_by_student_id = lambda sid: (_ for _ in ()).throw(DatabaseUnavailable("auto-pause"))
    r = s.get_student_fee(A(), "S010")
    assert r.status == 503 and r.headers["Retry-After"] == "20"


# ======================= no sensitive data in responses =======================
def test_responses_do_not_expose_email_or_object_ids():
    repo = SpyRepo(); s = svc(repo)
    responses = [s.get_my_fee(S()), s.get_student_fee(A(), "S010"), s.update_student_fee(A(), "S010", b'{"PaidAmount": 50000}'),
                 s.get_my_fee(None), s.get_student_fee(S(), "S010"), s.get_student_fee(A(), "S404"),
                 s.update_student_fee(A(), "S010", b'{"Email": "x@y.com"}')]
    for r in responses:
        text = json.dumps(r.body) + json.dumps(r.headers)
        assert "@" not in text and not GUID.search(text), text
        assert "Email" not in r.body and "EntraObjectId" not in r.body and "oid" not in r.body


# ======================= delegated scope (scp) validation =======================
@pytest.mark.parametrize("scp", ["access_as_user", "openid access_as_user", "access_as_user profile email", "profile  access_as_user", "a access_as_user b\tc"])
def test_valid_scope_claims_accepted(scp):
    v = TokenValidator(AUD, ISS, lambda t: PUBLIC_KEY)
    p = v.validate(make_token(extra={"scp": scp}))
    assert "access_as_user" in p.scopes


@pytest.mark.parametrize("scp", ["", " ", "openid profile", "access_as_user_admin", "xaccess_as_user", "access_as_users", "ACCESS_AS_USER",
                                 "Access_As_User", "access_as_user.read", "api://x/access_as_user", "access_as_user,openid", "user"])
def test_invalid_scope_values_rejected(scp):
    from fee_api.auth import ForbiddenError
    with pytest.raises(ForbiddenError):
        TokenValidator(AUD, ISS, lambda t: PUBLIC_KEY).validate(make_token(extra={"scp": scp}))


def test_missing_scp_rejected():
    from fee_api.auth import ForbiddenError
    with pytest.raises(ForbiddenError):
        TokenValidator(AUD, ISS, lambda t: PUBLIC_KEY).validate(make_token(drop=("scp",)))


@pytest.mark.parametrize("scp", [["access_as_user"], 5, True, {"access_as_user": 1}, None])
def test_non_string_scp_rejected(scp):
    """Entra v2 sends scp as ONE space-separated string; any other shape is not trusted."""
    from fee_api.auth import ForbiddenError
    claims_extra = {"scp": scp} if scp is not None else {}
    with pytest.raises(ForbiddenError):
        TokenValidator(AUD, ISS, lambda t: PUBLIC_KEY).validate(make_token(extra=claims_extra, drop=("scp",) if scp is None else ()))


def test_app_only_style_token_with_roles_but_no_scp_is_rejected_without_db_access():
    """e.g. a client-credentials token: roles may be present but there is no delegated scope."""
    repo = SpyRepo(forbid=True)
    tok = bearer(make_token(roles=("Administrator",), drop=("scp",)))
    s = svc(repo)
    for r in (s.get_my_fee(tok), s.get_student_fee(tok, "S010"), s.update_student_fee(tok, "S010", b'{"PaidAmount": 1}')):
        assert r.status == 403
    assert repo.calls == []


def test_wrong_scope_never_touches_database_and_returns_generic_403():
    repo = SpyRepo(forbid=True)
    r = svc(repo).get_my_fee(bearer(make_token(roles=("Student",), extra={"scp": "other.scope"})))
    assert r.status == 403 and repo.calls == [] and "scope" not in json.dumps(r.body).lower()


def test_scope_does_not_replace_role_requirement():
    """A valid scope alone grants nothing: roles are still required."""
    repo = SpyRepo(forbid=True)
    assert svc(repo).get_my_fee(bearer(make_token(roles=(), extra={"scp": "access_as_user"}))).status == 403


def test_other_checks_still_take_precedence_over_scope():
    """Invalid signature/audience/etc. stay 401 even when scp is fine; scope is only judged on otherwise valid tokens."""
    v = TokenValidator(AUD, ISS, lambda t: PUBLIC_KEY)
    for bad in (make_token(key=OTHER_KEY), make_token(aud="api://x"), make_token(exp_delta=-600), make_token(drop=("oid",))):
        with pytest.raises(AuthError):
            v.validate(bad)


def test_custom_required_scope_is_configurable():
    from fee_api.auth import ForbiddenError
    v = TokenValidator(AUD, ISS, lambda t: PUBLIC_KEY, required_scope="other.scope")
    assert "other.scope" in v.validate(make_token(extra={"scp": "other.scope"})).scopes
    with pytest.raises(ForbiddenError):
        v.validate(make_token())
