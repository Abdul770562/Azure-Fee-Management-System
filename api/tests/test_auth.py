import time

import jwt
import pytest

from fee_api.auth import AuthError, extract_bearer
from tests.conftest import AUD, ISS, OTHER_KEY, PUBLIC_KEY, make_token


def test_valid_token_returns_oid_and_roles(validator):
    tok = make_token(oid="11111111-1111-1111-1111-111111111111", roles=("Student",))
    p = validator.validate(tok)
    assert p.oid == "11111111-1111-1111-1111-111111111111"
    assert p.has_role("Student") and not p.has_role("Administrator")


def test_multiple_roles(validator):
    p = validator.validate(make_token(roles=("Student", "Administrator")))
    assert p.has_role("Student") and p.has_role("Administrator")


@pytest.mark.parametrize("kwargs", [
    {"exp_delta": -3600},                       # expired
    {"aud": "api://someone-else"},              # wrong audience
    {"iss": "https://evil.example/v2.0"},       # wrong issuer
    {"key": OTHER_KEY},                         # signed by a different key
    {"drop": ("exp",)},                         # no expiry
    {"drop": ("aud",)},
    {"drop": ("iss",)},
    {"drop": ("oid",)},                         # no oid
    {"extra": {"oid": "not-a-guid"}},           # malformed oid
])
def test_invalid_tokens_rejected(validator, kwargs):
    with pytest.raises(AuthError):
        validator.validate(make_token(**kwargs))


def test_alg_none_rejected(validator):
    tok = jwt.encode({"oid": "11111111-1111-1111-1111-111111111111", "roles": ["Administrator"], "aud": AUD, "iss": ISS,
                      "exp": int(time.time()) + 600}, key=None, algorithm="none")
    with pytest.raises(AuthError):
        validator.validate(tok)


def test_hs256_algorithm_confusion_rejected(validator):
    # attacker signs with HMAC using the public key bytes as the secret
    from cryptography.hazmat.primitives import serialization
    pem = PUBLIC_KEY.public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
    try:
        tok = jwt.encode({"oid": "11111111-1111-1111-1111-111111111111", "roles": ["Administrator"], "aud": AUD, "iss": ISS,
                          "exp": int(time.time()) + 600}, pem, algorithm="HS256")
    except Exception:
        pytest.skip("PyJWT refuses to build this token (already protected)")
    with pytest.raises(AuthError):
        validator.validate(tok)


def test_garbage_token_rejected(validator):
    with pytest.raises(AuthError):
        validator.validate("not.a.jwt")


@pytest.mark.parametrize("roles", [None, "Administrator", {"a": 1}, [1, None]])
def test_missing_or_malformed_roles_give_no_roles(validator, roles):
    tok = make_token(roles=None, extra={"roles": roles} if roles is not None else None)
    p = validator.validate(tok)
    assert not p.roles or p.roles == frozenset()


@pytest.mark.parametrize("header", [None, "", "Bearer", "Bearer ", "Basic abc", "Bearer a b", "token abc", "Bearerabc"])
def test_bad_authorization_headers(header):
    with pytest.raises(AuthError):
        extract_bearer(header)


def test_extract_bearer_ok():
    assert extract_bearer("Bearer abc.def.ghi") == "abc.def.ghi"
    assert extract_bearer("bearer abc") == "abc"
