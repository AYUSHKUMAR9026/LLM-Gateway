"""Exclusive stage marks: one small object per enabled HTTP request."""

from contextvars import ContextVar
from time import perf_counter

from app.observability.metrics import STAGES, Metrics

STAGE_INDEX = {stage: index for index, stage in enumerate(STAGES)}

CURRENT: ContextVar["Timing | None"] = ContextVar("stage_timing", default=None)


class Timing:
    __slots__ = ("last", "index", "children", *STAGES)

    def __init__(self, metrics: Metrics) -> None:
        self.last = perf_counter()
        self.index = 0
        for stage in STAGES:
            setattr(self, stage, 0.0)
        self.children = metrics.stage_children

    def mark(self, stage: str) -> None:
        now = perf_counter()
        previous = STAGES[self.index]
        setattr(self, previous, getattr(self, previous) + now - self.last)
        self.index, self.last = STAGE_INDEX[stage], now

    def finish(self) -> None:
        self.mark(STAGES[self.index])
        for child, stage in zip(self.children, STAGES, strict=True):
            child.observe(getattr(self, stage))

    @property
    def durations(self) -> tuple[float, ...]:
        return tuple(getattr(self, stage) for stage in STAGES)

    def header(self) -> str:
        return ", ".join(
            f"{stage};dur={value * 1000:.3f}"
            for stage, value in zip(STAGES, self.durations, strict=True)
        )


def mark(stage: str) -> None:
    current = CURRENT.get()
    if current is not None:
        try:
            current.mark(stage)
        except Exception:
            current.children[0]._error()
