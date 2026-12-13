"""App-scoped collector context, inherited by asynchronous background tasks."""

from contextvars import ContextVar

from app.observability.metrics import NULL, Child, Metrics

METRICS: ContextVar[Metrics | None] = ContextVar("prometheus_metrics", default=None)


def child(name: str, labels: tuple[str, ...]) -> Child:
    metrics = METRICS.get()
    try:
        return metrics.bind(name, *labels) if metrics is not None and metrics.enabled else NULL
    except Exception:
        Child(errors=metrics.errors if metrics else None)._error()
        return NULL


def inc(name: str, *labels: str, amount: float = 1) -> None:
    child(name, labels).inc(amount)


def observe(name: str, duration: float, *labels: str) -> None:
    child(name, labels).observe(duration)


def gauge(name: str, value: float, *labels: str) -> None:
    child(name, labels).set(value)
