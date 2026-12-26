"""Lỗi nghiệp vụ và định dạng lỗi chung: { "error": { "code", "message", "details" } }."""

import logging
from typing import Any

from crt_shared.errors import CrtError
from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.exc import DataError, DBAPIError, OperationalError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.core.audit import audit_error, audit_note

_logger = logging.getLogger("crt.error")


class AppError(Exception):
    status_code = 400

    def __init__(self, code: str, message: str, details: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details or {}


class BadRequestError(AppError):
    status_code = 400


class UnauthorizedError(AppError):
    status_code = 401


class ForbiddenError(AppError):
    status_code = 403


class NotFoundError(AppError):
    status_code = 404


class ConflictError(AppError):
    status_code = 409


class PayloadTooLargeError(AppError):
    status_code = 413


class ServiceUnavailableError(AppError):
    status_code = 503


_HTTP_CODES = {
    401: "not_authenticated",
    403: "forbidden",
    404: "not_found",
    405: "method_not_allowed",
}


def error_body(code: str, message: str, details: dict[str, Any] | None = None) -> dict[str, Any]:
    return {"error": {"code": code, "message": message, "details": details or {}}}


async def _app_error_handler(request: Request, exc: AppError | CrtError) -> JSONResponse:
    # Ghi lý do lỗi nghiệp vụ (mã lỗi + thông điệp) cạnh dòng log request cùng req=<mã>
    _logger.log(
        logging.WARNING if exc.status_code >= 500 else logging.INFO,
        "%s %s -> %d code=%s msg=%s",
        request.method,
        request.url.path,
        exc.status_code,
        exc.code,
        exc.message,
    )
    audit_error(exc.code, exc.message)
    headers = {"WWW-Authenticate": "Bearer"} if exc.status_code == 401 else None
    return JSONResponse(
        status_code=exc.status_code,
        content=error_body(exc.code, exc.message, exc.details),
        headers=headers,
    )


async def _validation_error_handler(_: Request, exc: RequestValidationError) -> JSONResponse:
    audit_error("validation_error", "Dữ liệu gửi lên không hợp lệ")
    # Chỉ ghi tên trường sai: `input` trong lỗi có thể là mật khẩu
    audit_note(
        invalid_fields=[".".join(map(str, e.get("loc", ())))[:100] for e in exc.errors()[:10]]
    )
    # Không trả `input` (có thể là mật khẩu, hoặc NaN / byte lạ không ghi ra JSON được)
    errors = [{k: e[k] for k in ("type", "loc", "msg") if k in e} for e in exc.errors()]
    return JSONResponse(
        status_code=422,
        content=error_body(
            "validation_error",
            "Dữ liệu gửi lên không hợp lệ",
            {"errors": jsonable_encoder(errors)},
        ),
    )


async def _http_error_handler(_: Request, exc: StarletteHTTPException) -> JSONResponse:
    code = _HTTP_CODES.get(exc.status_code, "http_error")
    # 400 ở đây là FastAPI không đọc được thân request (câu gốc bằng tiếng Anh)
    unreadable = exc.status_code == 400
    audit_error(code, "Dữ liệu gửi lên bị hỏng hoặc gửi dở" if unreadable else str(exc.detail))
    return JSONResponse(
        status_code=exc.status_code, content=error_body(code, str(exc.detail)), headers=exc.headers
    )


async def _data_error_handler(request: Request, exc: DataError) -> JSONResponse:
    """PostgreSQL từ chối giá trị người dùng gửi: ký tự NUL, số vượt BIGINT, NaN trong JSON."""
    _logger.warning(
        "%s %s -> 422 giá trị DB không nhận: %s",
        request.method,
        request.url.path,
        type(exc.orig).__name__,
    )
    message = "Dữ liệu gửi lên có giá trị không lưu được (số quá lớn hoặc ký tự không hợp lệ)"
    audit_error("validation_error", message)
    return JSONResponse(status_code=422, content=error_body("validation_error", message))


async def _database_error_handler(
    request: Request, exc: DBAPIError | PoolTimeoutError
) -> JSONResponse:
    """Mất kết nối PostgreSQL (DB tắt, mạng tới DB đứt, hết kết nối): 503 rõ ràng, không 500.

    Lỗi DB khác (sai dữ liệu, vi phạm ràng buộc chưa bắt...) vẫn là lỗi code -> 500.
    """
    if isinstance(exc, DBAPIError) and not (
        isinstance(exc, OperationalError) or exc.connection_invalidated
    ):
        raise exc
    _logger.error(
        "%s %s -> 503 mất kết nối DB: %s",
        request.method,
        request.url.path,
        getattr(exc, "orig", exc),
    )
    audit_error("database_unavailable", "Mất kết nối cơ sở dữ liệu")
    return JSONResponse(
        status_code=503,
        content=error_body(
            "database_unavailable",
            "Cơ sở dữ liệu tạm thời không truy cập được, vui lòng thử lại sau ít phút",
        ),
        headers={"Retry-After": "30"},
    )


def register_exception_handlers(app: FastAPI) -> None:
    app.add_exception_handler(AppError, _app_error_handler)
    # Lỗi từ thư viện dùng chung crt_shared (kho Drive, dữ liệu pipeline): cùng định dạng (D075)
    app.add_exception_handler(CrtError, _app_error_handler)
    app.add_exception_handler(RequestValidationError, _validation_error_handler)
    app.add_exception_handler(StarletteHTTPException, _http_error_handler)
    app.add_exception_handler(DataError, _data_error_handler)
    app.add_exception_handler(DBAPIError, _database_error_handler)
    app.add_exception_handler(PoolTimeoutError, _database_error_handler)
