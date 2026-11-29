"""Pagination for collection GETs. Keep legacy response bodies and advertise the next offset in a header."""

from collections.abc import Sequence
from typing import Annotated, TypeVar

from fastapi import Depends, Query, Response

from ..db import PageTotal

T = TypeVar("T")


class Page:
    def __init__(self, response: Response, limit: int | None = Query(None, ge=1, le=500, description="Page size. When another page exists, pass the X-Next-Offset response header as offset."),
                 offset: int = Query(0, ge=0, le=2_147_483_647), include_total: bool = False):
        self.response = response
        self.limit = limit
        self.offset = offset
        self.total = PageTotal() if include_total else None

    @property
    def lookahead(self) -> int | None:
        return None if self.limit is None else self.limit + 1

    def finish(self, rows: Sequence[T]) -> list[T]:
        """Rows already starting at offset, with one extra to detect a following page."""
        if self.total is not None and self.total.value is not None:
            self.response.headers["X-Total-Count"] = str(self.total.value)
        if self.limit is not None and len(rows) > self.limit:
            self.response.headers["X-Next-Offset"] = str(self.offset + self.limit)
        return list(rows[:self.limit])

    def slice(self, rows: Sequence[T]) -> list[T]:
        if self.limit is not None:
            self.response.headers["X-Total-Count"] = str(len(rows))
        end = None if self.lookahead is None else self.offset + self.lookahead
        return self.finish(rows[self.offset:end])


PageRequest = Annotated[Page, Depends(Page)]
