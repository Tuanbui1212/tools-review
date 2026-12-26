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
from app.controllers.storage_controller import callback_router as storage_callback_router
from app.core.audit import AuditMiddleware, audit_error
from app.core.config import get_settings
from app.core.errors import error_body, register_exception_handlers
from app.core.logging_setup import (
    client_ip,
    request_ctx_var,
    request_logger,
    setup_logging,
)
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
    # Dọn task treo / dọn _trash trên Drive KHÔNG chạy trong API:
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


@app.middleware("http")
async def log_requests(request: Request, call_next):
    """Ghi log mọi request (khai báo sau nên bọc cả middleware token, chỉ trong AuditMiddleware).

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
                client_ip(request),
            )
            audit_error("internal_error", "Lỗi máy chủ")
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
            level, "%s %s -> %d %.0fms%s ip=%s", method, path, status, ms, slow, client_ip(request)
        )
        response.headers["X-Request-ID"] = req_id
        return response
    finally:
        request_ctx_var.reset(token)


# Thêm sau cùng = ngoài cùng: thấy mã trạng thái cuối, kể cả 500 do log_requests tạo ra (M14)
app.add_middleware(AuditMiddleware)
# CORS bọc ngoài cùng: response 500 / 401 do middleware tự tạo cũng phải có header CORS
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(api_router, prefix="/api")
app.include_router(v1_router, prefix="/api/v1")
app.include_router(storage_callback_router)
