"""Settings come from environment variables only (no secrets in code or repo)."""
from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Mapping


class ConfigError(Exception):
    pass


@dataclass(frozen=True)
class Settings:
    tenant_id: str
    api_audience: str  # the API application's client-ID GUID (v2 access tokens carry the GUID as `aud`, not api://...)
    issuer: str
    jwks_uri: str
    sql_connection_string: str


def load_settings(env: Mapping[str, str] | None = None) -> Settings:
    env = os.environ if env is None else env
    missing = [k for k in ("ENTRA_TENANT_ID", "ENTRA_API_AUDIENCE", "SQL_CONNECTION_STRING") if not env.get(k)]
    if missing:
        raise ConfigError("Missing required settings: " + ", ".join(missing))
    tenant = env["ENTRA_TENANT_ID"]
    return Settings(
        tenant_id=tenant,
        api_audience=env["ENTRA_API_AUDIENCE"],
        issuer=env.get("ENTRA_ISSUER") or f"https://login.microsoftonline.com/{tenant}/v2.0",
        jwks_uri=env.get("ENTRA_JWKS_URI") or f"https://login.microsoftonline.com/{tenant}/discovery/v2.0/keys",
        sql_connection_string=env["SQL_CONNECTION_STRING"],
    )
