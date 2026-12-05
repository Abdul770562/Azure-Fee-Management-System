"""Azure Functions (Python v2 model) adapter. Thin: all logic lives in fee_api/. NOT deployed; local only."""
import json
import logging

import azure.functions as func

from fee_api.auth import TokenValidator, jwks_key_resolver
from fee_api.config import ConfigError, load_settings
from fee_api.handlers import ApiResponse, FeeService
from fee_api.repository import SqlFeeRepository
from reminder_functions import bp as reminder_blueprint

# Every route validates an Entra bearer token itself, so direct calls without a valid token are rejected.
# Whether to ALSO require a function key (APIM-held) is an open deployment decision (architecture.md section 12).
app = func.FunctionApp(http_auth_level=func.AuthLevel.ANONYMOUS)

app.register_functions(reminder_blueprint)  # Durable reminder workflow (Task 2)

_service: FeeService | None = None


def _get_service() -> FeeService:
    global _service
    if _service is None:
        s = load_settings()
        _service = FeeService(
            TokenValidator(s.api_audience, s.issuer, jwks_key_resolver(s.jwks_uri)),
            SqlFeeRepository(s.sql_connection_string),
        )
    return _service


def _respond(r: ApiResponse) -> func.HttpResponse:
    headers = {"Cache-Control": "no-store", **r.headers}
    return func.HttpResponse(json.dumps(r.body), status_code=r.status, mimetype="application/json", headers=headers)


def _run(call) -> func.HttpResponse:
    try:
        service = _get_service()
    except ConfigError:
        logging.error("API is not configured (missing settings)")
        return _respond(ApiResponse(500, {"error": "internal_error", "message": "An unexpected error occurred."}))
    return _respond(call(service))


@app.route(route="students/me/fee", methods=["GET"])
def get_my_fee(req: func.HttpRequest) -> func.HttpResponse:
    return _run(lambda s: s.get_my_fee(req.headers.get("Authorization")))


@app.route(route="students/{studentId}/fee", methods=["GET"])
def get_student_fee(req: func.HttpRequest) -> func.HttpResponse:
    return _run(lambda s: s.get_student_fee(req.headers.get("Authorization"), req.route_params.get("studentId")))


@app.route(route="students/{studentId}/fee", methods=["PATCH"])
def update_student_fee(req: func.HttpRequest) -> func.HttpResponse:
    return _run(lambda s: s.update_student_fee(req.headers.get("Authorization"), req.route_params.get("studentId"), req.get_body()))
