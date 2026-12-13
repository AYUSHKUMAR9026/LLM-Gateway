"""Measure pool acquisition including waits inside SQLAlchemy's async greenlet."""

from time import perf_counter

from sqlalchemy.pool import AsyncAdaptedQueuePool, ConnectionPoolEntry

from app.observability.context import METRICS, child


class MeasuredPool(AsyncAdaptedQueuePool):
    def _do_get(self) -> ConnectionPoolEntry:
        metrics = METRICS.get()
        if metrics is None or not metrics.enabled:
            return super()._do_get()
        waiting = child("db_pool_waiting", ())
        waiting.inc()
        started = perf_counter()
        try:
            return super()._do_get()
        finally:
            waiting.dec()
            child("db_acquire_seconds", ()).observe(perf_counter() - started)
