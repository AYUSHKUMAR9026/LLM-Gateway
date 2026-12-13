"""Content-free request log correlation, inherited by request child tasks."""

from contextvars import ContextVar

CONTEXT: ContextVar[dict[str, str] | None] = ContextVar("log_context", default=None)


def update(**values: str) -> None:
    current = CONTEXT.get()
    if current is not None:
        current.update(values)
