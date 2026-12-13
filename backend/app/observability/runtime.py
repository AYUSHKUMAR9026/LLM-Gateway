"""Exposure and runtime probes. Scrape rendering runs on a worker thread."""

import asyncio
import gc
import os
import secrets
import socket
from contextlib import suppress
from time import perf_counter
from typing import Any

import uvicorn
from prometheus_client import (
    CONTENT_TYPE_LATEST,
    CollectorRegistry,
    PlatformCollector,
    ProcessCollector,
    generate_latest,
    multiprocess,
)
from starlette.responses import Response
from starlette.types import Receive, Scope, Send

from app.core.config import Settings
from app.observability.metrics import Metrics


class Exposure:
    def __init__(self, metrics: Metrics, token: str | None = None) -> None:
        self.metrics, self.token = metrics, token

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            return
        if scope["path"] != "/metrics" or not self.metrics.enabled:
            response = Response(status_code=404)
        elif self.token is not None and not any(
            key == b"authorization"
            and secrets.compare_digest(value, b"Bearer " + self.token.encode())
            for key, value in scope["headers"]
        ):
            response = Response(status_code=401)
        else:
            try:
                registry = self.metrics.exposition_registry
                if os.getenv("PROMETHEUS_MULTIPROC_DIR"):
                    registry = CollectorRegistry()
                    multiprocess.MultiProcessCollector(registry)  # type: ignore[no-untyped-call]
                payload = await asyncio.to_thread(generate_latest, registry)
                response = Response(payload, headers={"Content-Type": CONTENT_TYPE_LATEST})
            except Exception:
                self.metrics.bind("metrics_errors").inc()
                response = Response(status_code=503)
        await response(scope, receive, send)


class Runtime:
    def __init__(self, metrics: Metrics, settings: Settings) -> None:
        self.metrics, self.settings = metrics, settings
        self.tasks: list[asyncio.Task[None]] = []
        self.server: uvicorn.Server | None = None
        self.socket: socket.socket | None = None
        self.gc_started = [0.0, 0.0, 0.0]
        self.gc_children = tuple(metrics.bind("gc_pause_seconds", str(i)) for i in range(3))
        self.lag = metrics.bind("event_loop_lag_seconds")

    def gc_callback(self, phase: str, info: dict[str, Any]) -> None:
        try:
            generation = info["generation"]
            if phase == "start":
                self.gc_started[generation] = perf_counter()
            elif self.gc_started[generation]:
                self.gc_children[generation].observe(perf_counter() - self.gc_started[generation])
                self.gc_started[generation] = 0
        except Exception:
            self.metrics.bind("metrics_errors").inc()

    async def probe(self) -> None:
        while True:
            started = perf_counter()
            await asyncio.sleep(0.1)
            self.lag.observe(max(0, perf_counter() - started - 0.1))

    async def start(self) -> None:
        if not self.metrics.enabled:
            return
        try:
            if not os.getenv("PROMETHEUS_MULTIPROC_DIR"):
                process = ProcessCollector(registry=self.metrics.registry)
                platform = PlatformCollector(registry=self.metrics.registry)
                self.metrics.exposition_registry.register(process)
                self.metrics.exposition_registry.register(platform)
            gc.callbacks.append(self.gc_callback)
            self.tasks.append(asyncio.create_task(self.probe(), name="metrics-loop-probe"))
            if self.settings.metrics_mode == "separate_port":
                self.socket = socket.socket()
                self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                self.socket.bind(("0.0.0.0", self.settings.metrics_port))
                self.socket.listen(128)
                self.socket.setblocking(False)
                self.server = uvicorn.Server(
                    uvicorn.Config(
                        Exposure(self.metrics),
                        lifespan="off",
                        access_log=False,
                        log_config=None,
                    )
                )
                self.tasks.append(
                    asyncio.create_task(
                        self.server.serve(sockets=[self.socket]),
                        name="metrics-server",
                    )
                )
        except Exception:
            self.metrics.bind("metrics_errors").inc()

    async def close(self) -> None:
        if self.gc_callback in gc.callbacks:
            gc.callbacks.remove(self.gc_callback)
        if self.server is not None:
            self.server.should_exit = True
        for task in self.tasks:
            if task.get_name() == "metrics-server" and self.server and self.server.started:
                try:
                    await asyncio.wait_for(asyncio.shield(task), 2)
                    continue
                except TimeoutError:
                    pass
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
        if self.socket is not None:
            self.socket.close()
