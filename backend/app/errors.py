"""Uniform API error envelope and exception handlers (PLAN.md §8 Errors)."""

from __future__ import annotations

import logging
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.routing import Match

logger = logging.getLogger(__name__)


class ApiError(Exception):
    """An error rendered as ``{"error": {"code", "message", "details"}}``."""

    def __init__(
        self,
        status: int,
        code: str,
        message: str,
        details: list[dict] | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.details = details
        self.headers = headers

    def to_dict(self) -> dict:
        """``{code, message}`` -- the shape used for failed chat actions."""
        return {"code": self.code, "message": self.message}

    def envelope(self) -> dict:
        return {"error": {"code": self.code, "message": self.message, "details": self.details}}

    def __repr__(self) -> str:
        return f"ApiError({self.status}, {self.code!r}, {self.message!r})"


class ChatInvalidatedError(ApiError):
    def __init__(self) -> None:
        super().__init__(
            409,
            "chat_invalidated_by_reset",
            "The portfolio was reset while this chat request was in progress",
        )


def validation_error(field: str, problem: str) -> ApiError:
    return ApiError(
        422,
        "validation_error",
        f"Invalid {field}: {problem}",
        details=[{"field": field, "problem": problem}],
    )


def not_found(message: str = "Not found") -> ApiError:
    return ApiError(404, "not_found", message)


def error_response(err: ApiError) -> JSONResponse:
    return JSONResponse(status_code=err.status, content=err.envelope(), headers=err.headers)


_STATUS_CODES = {
    400: "invalid_request",
    404: "not_found",
    405: "method_not_allowed",
    422: "validation_error",
}


def _loc_to_field(loc: tuple | list) -> str:
    parts = [str(p) for p in loc if p not in ("body", "query", "path")]
    return ".".join(parts) if parts else "body"


def _validation_problem(err: dict[str, Any]) -> str:
    etype = err.get("type", "")
    msg = err.get("msg", "invalid value")
    if etype == "missing":
        return "is required"
    if etype == "extra_forbidden":
        return "is not allowed"
    return msg[0].lower() + msg[1:] if msg else "invalid value"


def _allowed_methods(request: Request) -> list[str]:
    """Union of methods of every route matching the path (Starlette only reports the first)."""
    methods: set[str] = set()
    app = request.scope.get("app")
    scope = dict(request.scope)
    scope["path"] = request.scope.get("path", "")
    for route in getattr(getattr(app, "router", None), "routes", []):
        route_methods = getattr(route, "methods", None)
        if not route_methods:
            continue
        match, _ = route.matches({**scope, "method": next(iter(route_methods))})
        if match == Match.FULL:
            methods |= set(route_methods)
    order = ["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"]
    return sorted(methods, key=lambda m: order.index(m) if m in order else len(order))


def install_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(ApiError)
    async def _api_error(request: Request, exc: ApiError) -> JSONResponse:
        return error_response(exc)

    @app.exception_handler(RequestValidationError)
    async def _validation(request: Request, exc: RequestValidationError) -> JSONResponse:
        errors = exc.errors()
        # Malformed JSON / non-object bodies are request errors, not field errors.
        for e in errors:
            etype = e.get("type", "")
            if etype == "json_invalid":
                return error_response(
                    ApiError(400, "invalid_request", "Request body is not valid JSON")
                )
            loc = tuple(e.get("loc", ()))
            if etype in ("model_attributes_type", "dict_type") and loc == ("body",):
                return error_response(
                    ApiError(400, "invalid_request", "Request body must be a JSON object")
                )
        details = [{"field": _loc_to_field(e.get("loc", ())), "problem": _validation_problem(e)}
                   for e in errors]
        first = details[0] if details else {"field": "body", "problem": "invalid"}
        return error_response(
            ApiError(422, "validation_error",
                     f"Invalid {first['field']}: {first['problem']}", details=details)
        )

    @app.exception_handler(StarletteHTTPException)
    async def _http(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        code = _STATUS_CODES.get(exc.status_code, "internal_error" if exc.status_code >= 500
                                 else "invalid_request")
        if exc.status_code == 404:
            message = "Not found"
        elif exc.status_code == 405:
            message = "Method not allowed"
        else:
            message = str(exc.detail) if exc.detail else "Request error"
        headers = dict(exc.headers) if getattr(exc, "headers", None) else None
        if exc.status_code == 405:
            allowed = _allowed_methods(request)
            if allowed:
                headers = {**(headers or {}), "Allow": ", ".join(allowed)}
        return error_response(ApiError(exc.status_code, code, message, headers=headers))

    @app.exception_handler(Exception)
    async def _unhandled(request: Request, exc: Exception) -> JSONResponse:
        logger.exception("Unhandled error on %s %s", request.method, request.url.path)
        return error_response(ApiError(500, "internal_error", "Internal server error"))
