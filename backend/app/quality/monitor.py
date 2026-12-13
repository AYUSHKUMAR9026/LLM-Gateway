"""Bounded post-response evaluation; queued log rows avoid update/insert races."""

import asyncio
import random
from collections.abc import Awaitable, Callable
from typing import Any

from app.core.auth import AuthContext
from app.observability.context import inc, observe
from app.observability.correlation import CONTEXT
from app.quality.evaluator import EvaluationInput, Evaluator, QualityVerdict


def verdict_fields(verdict: QualityVerdict, source: str) -> dict[str, Any]:
    return {
        "quality_verdict": verdict.verdict,
        "quality_score": verdict.score,
        "quality_failed_checks": verdict.failed_checks,
        "quality_source": source,
        "evaluation_latency_us": verdict.latency_us,
    }


class QualityMonitor:
    def __init__(
        self,
        evaluator: Evaluator,
        submit: Callable[[dict[str, Any]], None],
        *,
        size: int = 256,
        rng: random.Random | None = None,
    ) -> None:
        self.evaluator, self.submit_record = evaluator, submit
        self.queue: asyncio.Queue[
            tuple[dict[str, Any], EvaluationInput, str, str, AuthContext | None]
        ] = asyncio.Queue(size)
        self.rng = rng or random.Random()
        self.judge: (
            Callable[
                [dict[str, Any], EvaluationInput, str, QualityVerdict, AuthContext], Awaitable[None]
            ]
            | None
        ) = None
        self.dropped = 0
        self.sampled = 0
        self.failures = 0
        self.task: asyncio.Task[None] | None = None

    def start(self) -> None:
        self.task = asyncio.create_task(self._run(), name="quality-monitor")

    def submit(
        self,
        record: dict[str, Any],
        request: EvaluationInput,
        text: str,
        finish: str,
        rate: float,
        context: AuthContext | None = None,
    ) -> None:
        if self.rng.random() >= rate:
            self.submit_record(record)
            return
        try:
            self.queue.put_nowait((record, request, text[:20001], finish, context))
        except asyncio.QueueFull:
            self.dropped += 1
            self.submit_record(record)

    async def _run(self) -> None:
        while True:
            record, request, text, finish, context = await self.queue.get()
            correlation = CONTEXT.set(
                {
                    "request_id": str(record.get("id", "unknown")),
                    "tenant_slug": context.tenant_slug if context else "unknown",
                    "model_alias": record.get("requested_model", "unknown"),
                    "cascade_outcome": record.get("cascade_outcome") or "none",
                }
            )
            try:
                try:
                    verdict = self.evaluator.evaluate(request, text, finish_reason=finish)
                    record.update(verdict_fields(verdict, "monitor"))
                    inc(
                        "quality_verdicts",
                        record.get("final_tier") or "other",
                        record.get("resolved_model") or "other",
                        verdict.verdict,
                    )
                    observe("evaluator_duration_seconds", verdict.latency_us / 1000000)
                    for check in verdict.checks:
                        if check.status == "fail":
                            inc("failed_checks", check.name)
                    self.sampled += 1
                    if self.judge is not None and context is not None:
                        await self.judge(record, request, text, verdict, context)
                except Exception:
                    self.failures += 1
            finally:
                try:
                    self.submit_record(record)
                    self.queue.task_done()
                finally:
                    CONTEXT.reset(correlation)

    async def close(self) -> None:
        try:
            await asyncio.wait_for(self.queue.join(), 2)
        except TimeoutError:
            pass
        finally:
            if self.task is not None:
                self.task.cancel()
                await asyncio.gather(self.task, return_exceptions=True)
            while not self.queue.empty():
                record, *_ = self.queue.get_nowait()
                self.submit_record(record)
                self.dropped += 1
                self.queue.task_done()
