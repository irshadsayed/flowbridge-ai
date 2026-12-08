"""Domain exceptions.

Each exception carries an HTTP status and a stable machine-readable `code`, so
API clients get consistent error bodies and the business logic never has to
import FastAPI.
"""

from typing import Any


class AppError(Exception):
    status_code = 400
    code = "app_error"

    def __init__(self, message: str, *, code: str | None = None, details: Any = None):
        super().__init__(message)
        self.message = message
        self.details = details
        if code:
            self.code = code


class NotFoundError(AppError):
    status_code = 404
    code = "not_found"


class ConflictError(AppError):
    status_code = 409
    code = "conflict"


class UnprocessableError(AppError):
    status_code = 422
    code = "unprocessable"


class InvalidTransitionError(ConflictError):
    code = "invalid_status_transition"


class WebhookAuthError(AppError):
    status_code = 401
    code = "invalid_webhook_signature"


class ExternalServiceError(AppError):
    """A partner API is unreachable / returning 5xx even after retries (transient)."""

    status_code = 502
    code = "external_service_unavailable"


class ExternalRejectedError(AppError):
    """A partner API understood the request and refused it (4xx, permanent)."""

    status_code = 502
    code = "external_request_rejected"


class PaymentDeclinedError(ExternalRejectedError):
    code = "payment_declined"
