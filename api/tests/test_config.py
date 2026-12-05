import pytest

from fee_api.config import ConfigError, load_settings


def test_defaults_derived_from_tenant():
    s = load_settings({"ENTRA_TENANT_ID": "t1", "ENTRA_API_AUDIENCE": "api://x", "SQL_CONNECTION_STRING": "cs"})
    assert s.issuer == "https://login.microsoftonline.com/t1/v2.0"
    assert s.jwks_uri == "https://login.microsoftonline.com/t1/discovery/v2.0/keys"


def test_overrides():
    s = load_settings({"ENTRA_TENANT_ID": "t1", "ENTRA_API_AUDIENCE": "a", "SQL_CONNECTION_STRING": "cs",
                       "ENTRA_ISSUER": "https://sts.windows.net/t1/", "ENTRA_JWKS_URI": "https://example/keys"})
    assert s.issuer == "https://sts.windows.net/t1/" and s.jwks_uri == "https://example/keys"


@pytest.mark.parametrize("missing", ["ENTRA_TENANT_ID", "ENTRA_API_AUDIENCE", "SQL_CONNECTION_STRING"])
def test_missing_required(missing):
    env = {"ENTRA_TENANT_ID": "t1", "ENTRA_API_AUDIENCE": "a", "SQL_CONNECTION_STRING": "cs"}
    env.pop(missing)
    with pytest.raises(ConfigError) as e:
        load_settings(env)
    assert missing in str(e.value) and "cs" not in str(e.value).replace("SQL_CONNECTION_STRING", "")
