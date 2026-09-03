import logging

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.exc import IntegrityError

from app.core.request_context import current_request_id
from app.core.response import error

logger = logging.getLogger(__name__)


def register_exception_handlers(app: FastAPI) -> None:
    @app.exception_handler(RequestValidationError)
    async def validation_error(_: Request, exc: RequestValidationError):
        # Pydantic v2 leaves the raising ValueError instance inside
        # errors()[i]["ctx"]["error"], which JSONResponse cannot serialize.
        # Keep the readable message and drop the live exception objects.
        safe_errors = [{key: value for key, value in item.items()
                        if key != "ctx"} or item for item in exc.errors()]
        return JSONResponse(status_code=422, content=error(
            "validation_error", "Request validation failed", current_request_id(), safe_errors))

    @app.exception_handler(HTTPException)
    async def http_error(_: Request, exc: HTTPException):
        code = "unauthorized" if exc.status_code == 401 else "forbidden" if exc.status_code == 403 else "not_found" if exc.status_code == 404 else "request_error"
        return JSONResponse(status_code=exc.status_code, content=error(
            code, str(exc.detail), current_request_id()))

    @app.exception_handler(IntegrityError)
    async def integrity_error(_: Request, __: IntegrityError):
        return JSONResponse(status_code=409, content=error(
            "conflict", "The requested change conflicts with existing data", current_request_id()))

    @app.exception_handler(ValueError)
    async def value_error(_: Request, exc: ValueError):
        return JSONResponse(status_code=400, content=error(
            "invalid_operation", str(exc), current_request_id()))

    @app.exception_handler(Exception)
    async def unhandled_error(_: Request, exc: Exception):
        logger.exception("unhandled request error", exc_info=exc)
        return JSONResponse(status_code=500, content=error(
            "internal_error", "An internal server error occurred", current_request_id()))
