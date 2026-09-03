from typing import Any, Generic, TypeVar

from pydantic import BaseModel, Field

T = TypeVar("T")


class Page(BaseModel, Generic[T]):
    items: list[T]
    page: int = Field(ge=1)
    page_size: int = Field(ge=1, le=200)
    total: int = Field(ge=0)
    has_next: bool


def success(data: Any, request_id: str | None = None) -> dict[str, Any]:
    return {"data": data, "request_id": request_id}


def error(code: str, message: str, request_id: str | None = None,
          details: Any = None) -> dict[str, Any]:
    return {"error": {"code": code, "message": message, "details": details},
            "request_id": request_id}
