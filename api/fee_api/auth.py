"""Entra ID access-token validation. Identity and roles come ONLY from a validated token."""
from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Callable

import jwt  # PyJWT

ROLE_STUDENT = "Student"
ROLE_ADMIN = "Administrator"
REQUIRED_SCOPE = "access_as_user"  # delegated scope exposed by the fee-management-api registration


class AuthError(Exception):
    """Missing/invalid token -> HTTP 401."""


class AuthUnavailableError(Exception):
    """Signing keys could not be fetched (identity provider unreachable) -> HTTP 503, not 401."""


class ForbiddenError(Exception):
    """Valid token but not allowed -> HTTP 403."""


@dataclass(frozen=True)
class Principal:
    oid: str
    roles: frozenset
    scopes: frozenset = frozenset()

    def has_role(self, role: str) -> bool:
        return role in self.roles


def extract_bearer(header: str | None) -> str:
    if not header:
        raise AuthError("missing Authorization header")
    parts = header.split(" ")
    if len(parts) != 2 or parts[0].lower() != "bearer" or not parts[1].strip():
        raise AuthError("Authorization header must be 'Bearer <token>'")
    return parts[1].strip()


class TokenValidator:
    """Validates signature (RS256 only), issuer, audience, expiry, the delegated scope (`scp`) and extracts oid + roles.

    A token without the exact scope `access_as_user` (e.g. an app-only token, or a user token
    issued for another purpose) is refused with ForbiddenError (HTTP 403, "insufficient scope").
    The audience is the API application's client-ID GUID (v2 access tokens).

    key_resolver(token) -> public key used to verify the signature. In production it is
    JWKS-based (see jwks_key_resolver); tests inject a local key.
    """

    def __init__(self, audience: str, issuer: str, key_resolver: Callable[[str], object], leeway_seconds: int = 60,
                 required_scope: str = REQUIRED_SCOPE):
        self._required_scope = required_scope
        self._audience = audience
        self._issuer = issuer
        self._key_resolver = key_resolver
        self._leeway = leeway_seconds

    def validate(self, token: str) -> Principal:
        try:
            key = self._key_resolver(token)
            claims = jwt.decode(
                token,
                key=key,
                algorithms=["RS256"],  # never trust the token's own alg choice
                audience=self._audience,
                issuer=self._issuer,
                leeway=self._leeway,
                options={"require": ["exp", "iss", "aud"]},
            )
        except jwt.exceptions.PyJWKClientConnectionError as exc:
            raise AuthUnavailableError("could not fetch signing keys") from exc
        except Exception as exc:  # any failure to validate = unauthenticated; never leak details to caller
            raise AuthError(f"token validation failed: {type(exc).__name__}") from exc

        try:
            oid = str(uuid.UUID(str(claims.get("oid", ""))))
        except ValueError as exc:
            raise AuthError("token has no valid oid claim") from exc

        roles = claims.get("roles")
        role_set = frozenset(r for r in roles if isinstance(r, str)) if isinstance(roles, list) else frozenset()

        # `scp` is a single space-separated string in Entra v2 delegated tokens. Exact, case-sensitive
        # membership only (no substring match); any other type counts as "no scopes".
        scp = claims.get("scp")
        scopes = frozenset(scp.split()) if isinstance(scp, str) else frozenset()
        if self._required_scope not in scopes:
            raise ForbiddenError(f"token lacks required scope '{self._required_scope}'")
        return Principal(oid=oid, roles=role_set, scopes=scopes)


def jwks_key_resolver(jwks_uri: str) -> Callable[[str], object]:
    """Production resolver: fetches/caches Entra signing keys. Contacts the network ONLY when called at runtime."""
    client = jwt.PyJWKClient(jwks_uri, cache_keys=True)
    return lambda token: client.get_signing_key_from_jwt(token).key
