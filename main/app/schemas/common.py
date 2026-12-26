from dataclasses import dataclass

from pydantic import BaseModel

MAX_PAGE_SIZE = 100


@dataclass(frozen=True)
class PageParams:
    page: int
    page_size: int

    @property
    def offset(self) -> int:
        # Trang lớn quá BIGINT: vẫn là "vượt quá trang cuối" -> rỗng, không để DB báo lỗi
        return min((self.page - 1) * self.page_size, 2**63 - 1)


class Page[T](BaseModel):
    items: list[T]
    page: int
    page_size: int
    total: int


class ErrorDetail(BaseModel):
    code: str
    message: str
    details: dict


class ErrorResponse(BaseModel):
    error: ErrorDetail
