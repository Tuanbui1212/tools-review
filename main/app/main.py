import asyncio
import logging
import secrets
import time
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import anyio.to_thread
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app import __version__
from app.controllers.router import api_router, v1_router
from app.core.config import get_settings
from app.core.errors import error_body, register_exception_handlers
from app.core.logging_setup import request_ctx_var, request_logger, setup_logging
from app.integrations.storage import ensure_bucket
from app.schemas.common import ErrorResponse

settings = get_settings()
setup_logging(
    settings.log_dir, level=settings.log_level, retention_days=settings.log_retention_days
)

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    # Nới số luồng cho endpoint đồng bộ (mặc định 40) để upload / chờ worker không làm nghẽn API
    anyio.to_thread.current_default_thread_limiter().total_tokens = settings.threadpool_size
    await asyncio.to_thread(ensure_bucket)
    # Dọn task treo / dọn _trash trên Drive / file mồ côi KHÔNG chạy trong API:
    # process batch riêng ở thư mục batch/ (D074, D077).
    logger.info(
        "Main khởi động: version=%s env=%s storage=%s log_dir=%s",
        __version__,
        settings.environment,
        settings.storage_backend,
        settings.log_dir,
    )
    yield
    logger.info("Main dừng")


# Swagger UI: /docs, ReDoc: /redoc (D037)
app = FastAPI(
    title=settings.app_name,
    version=__version__,
    lifespan=lifespan,
    responses={
        400: {"model": ErrorResponse},
        401: {"model": ErrorResponse},
        403: {"model": ErrorResponse},
        404: {"model": ErrorResponse},
        409: {"model": ErrorResponse},
    },
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
register_exception_handlers(app)

INTERNAL_PREFIX = "/api/v1/internal/"


@app.middleware("http")
async def require_internal_token(request: Request, call_next):
    """API /internal/* chỉ dành cho Worker: bắt buộc header X-Internal-Token đúng khoá chung."""
    if request.url.path.startswith(INTERNAL_PREFIX):
        token = request.headers.get("x-internal-token", "")
        if not secrets.compare_digest(token.encode(), settings.internal_api_token.encode()):
            return JSONResponse(
                status_code=401,
                content=error_body("invalid_internal_token", "Thiếu hoặc sai X-Internal-Token"),
            )
    return await call_next(request)


def _client_ip(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else "-"


@app.middleware("http")
async def log_requests(request: Request, call_next):
    """Ghi log mọi request (khai báo sau cùng nên chạy ngoài cùng, bọc cả middleware token).

    - Mỗi request có mã req=<8 ký tự> (trả lại ở header X-Request-ID) để lọc log theo request.
    - Chỉ ghi path, KHÔNG ghi query string (URL media có chữ ký, WebSocket có token).
    - GET thành công + nhanh thì ghi DEBUG (không làm đầy file); còn lại ghi INFO/WARNING/ERROR.
    - Lỗi không bắt được: ghi đủ traceback và trả 500 đúng định dạng lỗi chung.
    """
    req_id = request.headers.get("x-request-id", "")[:32] or uuid.uuid4().hex[:8]
    ctx = {"req": req_id, "user": "-"}
    token = request_ctx_var.set(ctx)
    start = time.perf_counter()
    method, path = request.method, request.url.path
    try:
        try:
            response = await call_next(request)
        except Exception:
            ms = (time.perf_counter() - start) * 1000
            request_logger.exception(
                "%s %s -> 500 %.0fms ip=%s (lỗi không bắt được)",
                method,
                path,
                ms,
                _client_ip(request),
            )
            response = JSONResponse(
                status_code=500,
                content=error_body(
                    "internal_error", "Lỗi máy chủ, vui lòng thử lại sau", {"request_id": req_id}
                ),
            )
            response.headers["X-Request-ID"] = req_id
            return response
        ms = (time.perf_counter() - start) * 1000
        status = response.status_code
        if status >= 500:
            level = logging.ERROR
        elif status >= 400 or ms >= settings.slow_request_ms:
            level = logging.WARNING
        elif method in ("GET", "HEAD", "OPTIONS"):
            level = logging.DEBUG
        else:
            level = logging.INFO
        slow = " CHẬM" if ms >= settings.slow_request_ms else ""
        request_logger.log(
            level, "%s %s -> %d %.0fms%s ip=%s", method, path, status, ms, slow, _client_ip(request)
        )
        response.headers["X-Request-ID"] = req_id
        return response
    finally:
        request_ctx_var.reset(token)


app.include_router(api_router, prefix="/api")
app.include_router(v1_router, prefix="/api/v1")
