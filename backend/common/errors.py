from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(eq=False)
class AppError(Exception):
    code: str
    message: str
    details: dict[str, Any] = field(default_factory=dict)

    # Biểu diễn lỗi dạng "code: message" khi in hoặc ghi log.
    def __str__(self) -> str:
        return f"{self.code}: {self.message}"


# Tạo AppError từ mã lỗi, thông điệp và các chi tiết kèm theo.
def invalid(code: str, message: str, **details: Any) -> AppError:
    return AppError(code=code, message=message, details=details)

