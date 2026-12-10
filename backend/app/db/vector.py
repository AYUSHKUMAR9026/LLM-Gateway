"""Minimal pgvector SQL type; no NumPy/torch dependency in ordinary gateway installs."""

import json
from collections.abc import Callable
from typing import Any

from sqlalchemy.types import UserDefinedType


class Vector384(UserDefinedType[list[float]]):
    cache_ok = True

    def get_col_spec(self, **kw: Any) -> str:
        return "public.vector(384)"

    def bind_processor(self, dialect: Any) -> Callable[[Any], str]:
        return lambda value: json.dumps(value, allow_nan=False, separators=(",", ":"))

    def result_processor(self, dialect: Any, coltype: Any) -> Callable[[Any], Any]:
        return json.loads
