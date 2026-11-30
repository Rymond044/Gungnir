"""Counted pages shared by list endpoints; legacy callers still receive lists."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Page[T]:
    rows: list[T]
    total: int
    offset: int
    limit: int


def clamp_offset(total: int, offset: int, limit: int) -> int:
    return min(max(0, offset), max(0, (total - 1) // limit) * limit)
