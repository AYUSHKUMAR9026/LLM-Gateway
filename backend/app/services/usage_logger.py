import asyncio
import logging
import time
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from app.core.config import Settings
from app.db.session import SessionFactory
from app.observability.context import inc, observe
from app.quality.evaluator import Evaluator
from app.quality.monitor import QualityMonitor
from app.repositories.keys import KeyRepository
from app.repositories.usage import UsageRepository
from app.services.baseline import BaselinePricing


@dataclass(frozen=True)
class KeyTouch:
    key_id: UUID


class UsageLogger:
    def __init__(
        self, sessions: SessionFactory, settings: Settings, baseline: BaselinePricing | None = None
    ) -> None:
        self.sessions, self.settings = sessions, settings
        self.baseline = baseline
        self.queue: asyncio.Queue[dict[str, Any] | KeyTouch] = asyncio.Queue(
            settings.usage_queue_size
        )
        self.dropped_records = 0
        self.failed_records = 0
        self.dropped_touches = 0
        self._last_touch: dict[UUID, float] = {}
        self._task: asyncio.Task[None] | None = None
        self.quality = QualityMonitor(Evaluator(), self.submit)

    def start(self) -> None:
        self.quality.start()
        self._task = asyncio.create_task(self._run(), name="usage-writer")

    def submit(self, record: dict[str, Any]) -> None:
        if not self.settings.usage_logging_enabled:
            return
        try:
            self.queue.put_nowait(record)
        except asyncio.QueueFull:
            self.dropped_records += 1
            logging.getLogger("gateway").warning("usage_queue_full")

    def touch(self, key_id: UUID) -> None:
        now = time.monotonic()
        if now - self._last_touch.get(key_id, float("-inf")) < self.settings.key_last_used_interval:
            return
        try:
            self.queue.put_nowait(KeyTouch(key_id))
        except asyncio.QueueFull:
            self.dropped_touches += 1
            return
        if len(self._last_touch) >= self.settings.auth_cache_max_entries:
            self._last_touch.pop(next(iter(self._last_touch)))
        self._last_touch[key_id] = now

    async def _write(self, batch: list[dict[str, Any] | KeyTouch]) -> None:
        records = [item for item in batch if isinstance(item, dict)]
        touches = list({item.key_id for item in batch if isinstance(item, KeyTouch)})
        started = time.perf_counter()
        try:
            if self.baseline is not None:
                records = [self._with_baseline(record) for record in records]
            async with self.sessions.begin() as session:
                await UsageRepository(session).insert(records)
                if touches:
                    await KeyRepository(session).touch(
                        touches, self.settings.key_last_used_interval
                    )
        except Exception:
            inc("batch_insert_failures", "usage")
            raise
        finally:
            observe("batch_insert_seconds", time.perf_counter() - started, "usage")

    def _with_baseline(self, record: dict[str, Any]) -> dict[str, Any]:
        row = record.copy()
        inputs = row.pop("baseline_inputs", None)
        assert self.baseline is not None
        return dict(
            row,
            baseline_snapshotted=inputs is not None,
            baseline_cost=self.baseline.cost(*inputs) if inputs is not None else None,
        )

    async def _run(self) -> None:
        while True:
            batch = [await self.queue.get()]
            try:
                deadline = time.monotonic() + self.settings.usage_flush_interval
                while len(batch) < self.settings.usage_batch_size:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        break
                    try:
                        batch.append(self.queue.get_nowait())
                    except asyncio.QueueEmpty:
                        try:
                            batch.append(await asyncio.wait_for(self.queue.get(), remaining))
                        except TimeoutError:
                            break
                try:
                    await self._write(batch)
                except Exception:
                    # Independent transactions salvage healthy rows from a poisoned batch.
                    for item in batch:
                        try:
                            await self._write([item])
                        except Exception:
                            self.failed_records += isinstance(item, dict)
                            logging.getLogger("gateway").warning("usage_row_failed")
            except asyncio.CancelledError:
                self.dropped_records += sum(isinstance(item, dict) for item in batch)
                raise
            finally:
                for _ in batch:
                    self.queue.task_done()

    async def flush(self) -> None:
        await self.quality.queue.join()
        await self.queue.join()

    async def close(self) -> None:
        try:
            await self.quality.close()
            await asyncio.wait_for(self.flush(), self.settings.usage_shutdown_timeout)
        except TimeoutError:
            logging.getLogger("gateway").warning("usage_shutdown_timeout")
        finally:
            if self._task:
                self._task.cancel()
                await asyncio.gather(self._task, return_exceptions=True)
            while not self.queue.empty():
                item = self.queue.get_nowait()
                self.dropped_records += isinstance(item, dict)
                self.queue.task_done()
