import asyncio
import inspect
import time
from collections.abc import AsyncGenerator
from contextlib import aclosing
from itertools import chain
from typing import Any
from uuid import uuid4

import anyio

from app.core.auth import AuthContext
from app.core.config import Settings
from app.core.errors import GatewayError
from app.observability.context import observe
from app.observability.timing import mark
from app.providers.base import LLMProvider
from app.providers.errors import RequestDeadlineExceeded
from app.providers.mock import valid_script
from app.quality.cascade import CascadeEngine, quality_profile, skip_reason
from app.quality.evaluator import EvaluationInput, QualityVerdict
from app.quality.judge import JudgeService
from app.registry.models import ModelEntry, ModelRegistry
from app.routing.features import ADAPTIVE_VERSION
from app.routing.features import CONFIG as ROUTING_CONFIG
from app.routing.reasoning import effective_effort
from app.routing.router import Router
from app.schemas.chat import (
    ChatRequest,
    ChunkChoice,
    Delta,
    Message,
    NormalizedChunk,
    NormalizedResponse,
    Usage,
)
from app.services.accounting import RequestAccounting
from app.services.auth import model_allowed
from app.services.balancing import BalancedSelector
from app.services.cache import CacheService
from app.services.cache_generations import GenerationSnapshot
from app.services.executor import (
    CandidateSelector,
    ExecutionReport,
    Executor,
)
from app.services.health import InMemoryHealthStore
from app.services.limits import LimitService
from app.services.redis_metrics import provider_started


class Gateway:
    def __init__(
        self,
        models: ModelRegistry,
        providers: dict[str, LLMProvider],
        settings: Settings | None = None,
        *,
        selector: CandidateSelector | None = None,
        executor: Executor | None = None,
    ) -> None:
        self.models = models
        self.router = Router(models)
        self.cascades = CascadeEngine()
        self.judge = JudgeService()
        self.providers = providers
        self.limits: LimitService | None = None
        self.cache: CacheService | None = None
        config = settings or Settings()
        self.health = InMemoryHealthStore(config.health)
        self.available = {
            d.id
            for m in models.models
            for d in m.routes()
            if (
                "deployment:" + d.id in providers
                if m.deployments is not None
                else m.provider in providers
            )
        }
        self.selector = selector or BalancedSelector(
            models,
            self.health,
            self.available,
            exploration=config.health.exploration_probability,
            breaker_enabled=config.health.enabled,
            probe_concurrency=config.health.probe_concurrency,
        )
        self.executor = executor or Executor(providers, config, health=self.health)

    async def _candidates(self, chat: ChatRequest, model: ModelEntry) -> list[ModelEntry]:
        result = self.selector.select(chat, model)
        return await result if inspect.isawaitable(result) else result

    async def monitor_judge(
        self,
        record: dict[str, Any],
        request: EvaluationInput,
        text: str,
        verdict: QualityVerdict,
        context: AuthContext,
    ) -> None:
        if not self.judge.selected(context, verdict):
            return
        chat = ChatRequest(
            model=record["requested_model"],
            messages=[Message(role="user", content=m) for m in request.messages],
            max_tokens=request.max_tokens,
            response_format=request.response_format,
        )
        try:
            await self.judge.evaluate(
                self,
                context,
                chat,
                text,
                time.perf_counter() + context.judge_timeout,
                created_at=record["created_at"],
                ledger=record["judge_rows"],
                deterministic_verdict=verdict.verdict,
            )
        finally:
            row = record["judge_rows"][-1]
            record["judge_used"] = True
            record["judge_score"] = row["score"]
            record["cost"] += row["cost"]

    def _model(self, name: str) -> ModelEntry:
        # Disabled primaries remain addressable for their configured fallback chain.
        for model in self.models.models:
            if name == model.name or any(
                name == f"{d.provider}/{d.upstream_model}" for d in model.routes()
            ):
                return model
        raise KeyError(name)

    def resolve(
        self,
        chat: ChatRequest,
        mock_failure: str | None,
        context: AuthContext | None = None,
        accounting: RequestAccounting | None = None,
    ) -> tuple[ModelEntry, str | None]:
        suffix = None
        name = chat.model
        if name == "auto":
            if context is None or context.routing_mode != "on":
                raise GatewayError(
                    404, "Routing is not enabled for this tenant.", "model_not_found"
                )
            decision = self.router.decide(
                chat,
                context,
                accounting.route_policy_hint if accounting else "",
                accounting.route_tier_hint if accounting else "",
            )
            if (
                context.cascade_adaptive_bypass
                and context.cascade_mode == "on"
                and not skip_reason(chat, context, accounting.cascade_control if accounting else "")
                and decision.fallback_tiers
                and self.cascades.adaptive.active(str(context.tenant_id), decision)
            ):
                bypass = self.router.decide(
                    chat, context, decision.policy, decision.fallback_tiers[0]
                )
                decision = bypass.model_copy(
                    update={"reason_codes": [*bypass.reason_codes, "cascade_adaptive_bypass"]}
                )
            name = decision.routed_model
            if accounting is not None:
                accounting.route = decision
        elif context is not None and context.routing_mode == "shadow" and accounting is not None:
            try:
                accounting.route = self.router.decide(
                    chat, context, accounting.route_policy_hint, accounting.route_tier_hint
                )
            except GatewayError:
                self.router.failures += 1
        try:
            model = self._model(name)
        except KeyError as exc:
            name, separator, suffix = chat.model.rpartition(":")
            if not separator or not valid_script(suffix):
                raise GatewayError(
                    404, "The requested model does not exist.", "model_not_found"
                ) from exc
            try:
                model = self._model(name)
            except KeyError as nested:
                raise GatewayError(
                    404, "The requested model does not exist.", "model_not_found"
                ) from nested
            if model.provider != "mock":
                raise GatewayError(
                    404, "The requested model does not exist.", "model_not_found"
                ) from exc
        if accounting is not None:
            accounting.model = model
        if context is not None and not model_allowed(context, model.name):
            raise GatewayError(
                403, "The requested model is not allowed.", "model_not_allowed", "permission_error"
            )
        failure = (mock_failure or suffix) if model.provider == "mock" else None
        return model, failure

    async def _admit(
        self,
        chat: ChatRequest,
        model: ModelEntry,
        context: AuthContext | None,
        accounting: RequestAccounting | None,
        report: ExecutionReport | None,
    ) -> None:
        mark("admission")
        if self.limits is None or context is None or accounting is None:
            return
        accounting.limits = self.limits
        started = time.perf_counter()
        remaining = report.budget_seconds if report is not None else None
        try:
            async with asyncio.timeout(remaining):
                accounting.admission = await self.limits.admit(
                    context, chat, model.name, accounting.id, created_at=accounting.created_at
                )
        except TimeoutError:
            raise RequestDeadlineExceeded() from None
        finally:
            if report is not None and report.budget_seconds is not None:
                report.budget_seconds -= time.perf_counter() - started

    def _generation_snapshot(
        self,
        chat: ChatRequest,
        model: ModelEntry,
        context: AuthContext | None,
        accounting: RequestAccounting | None,
    ) -> GenerationSnapshot | None:
        if self.cache is None or context is None or accounting is None:
            return None
        alias = "auto" if chat.model == "auto" else model.name
        return self.cache.capture_generation(chat, context, alias, accounting.cache_tags)

    async def _cached(
        self,
        chat: ChatRequest,
        model: ModelEntry,
        context: AuthContext | None,
        accounting: RequestAccounting | None,
        report: ExecutionReport | None,
        generation_snapshot: GenerationSnapshot | None = None,
    ) -> NormalizedResponse | None:
        mark("cache_lookup")
        if self.cache is None or context is None or accounting is None:
            return None
        accounting.cache_service = self.cache
        accounting.effective_reasoning = effective_effort(
            chat, model.provider, model.upstream_model
        )
        result = self.cache.eligible(
            chat,
            context,
            model.cache,
            accounting.cache_control,
            tags_header=accounting.cache_tags,
            cache_version=(
                ROUTING_CONFIG.policy_version if chat.model == "auto" else model.cache_version
            )
            + context.provider_config_version
            + (
                ":" + model.name + ":" + ADAPTIVE_VERSION
                if context.credential_mode == "byok" and chat.model == "auto"
                else ":" + model.name
                if context.credential_mode == "byok"
                else ""
            )
            + (
                ":" + ADAPTIVE_VERSION + ":" + str(accounting.effective_reasoning)
                if chat.reasoning_effort == "auto"
                else ""
            ),
            model_ttl=model.cache_ttl_seconds,
            request_ttl=accounting.cache_ttl,
            generation_alias="auto" if chat.model == "auto" else model.name,
            generation_snapshot=generation_snapshot,
            routing_policy=accounting.route.policy if accounting.route else "",
            tier_hint=accounting.route_tier_hint if chat.model == "auto" else "",
            quality_profile=quality_profile(
                chat, context, accounting.cascade_control, self.cascades.evaluator.version
            )
            if context.cache_mode != "off"
            else "unevaluated",
        )
        accounting.cache = result
        if not result.policy.lookup:
            return None
        started = time.perf_counter()
        try:
            remaining = report.budget_seconds if report is not None else None
            async with asyncio.timeout(remaining):
                await self.cache.lookup(result)
        except TimeoutError:
            raise RequestDeadlineExceeded() from None
        finally:
            accounting.cache_lookup_ms = (time.perf_counter() - started) * 1000
            observe("cache_lookup_seconds", time.perf_counter() - started, "combined")
            if report is not None and report.budget_seconds is not None:
                report.budget_seconds -= time.perf_counter() - started
        if result.entry is None:
            return None
        response = result.entry.response.model_copy(
            update={
                "id": "chatcmpl-" + uuid4().hex,
                "created": int(time.time()),
                "model": chat.model,
            }
        )
        accounting.effective_reasoning = effective_effort(
            chat, result.entry.original_provider, result.entry.original_model
        )
        accounting.response(response)
        accounting.cascade_outcome = "skipped_streaming" if chat.stream else "none"
        accounting.cached_cascade_steps = 0
        producer = next(
            (
                m
                for m in self.models.models
                if any(
                    d.provider == result.entry.original_provider
                    and d.upstream_model == result.entry.original_model
                    and (
                        result.entry.original_deployment is None
                        or d.id == result.entry.original_deployment
                    )
                    for d in m.routes()
                )
            ),
            None,
        )
        if chat.model == "auto" and producer is not None and accounting.route is not None:
            accounting.model = producer
            accounting.served_route = accounting.route.model_copy(
                update={"routed_tier": producer.tier, "routed_model": producer.name}
            )
        if result.entry.quality_metadata:
            metadata = result.entry.quality_metadata
            accounting.cached_quality = metadata
            accounting.cached_quality_verdict = metadata["verdict"]
            accounting.model = next(
                (m for m in self.models.models if m.name == metadata.get("producing_model")),
                accounting.model,
            )
            if accounting.route is not None:
                accounting.served_route = accounting.route.model_copy(
                    update={
                        "routed_tier": metadata["producing_tier"],
                        "routed_model": metadata["producing_model"],
                    }
                )
        return response

    async def execute_step(
        self,
        chat: ChatRequest,
        model: ModelEntry,
        context: AuthContext | None,
        report: ExecutionReport,
        failure: str | None = None,
    ) -> NormalizedResponse:
        mark("execute")
        budget = report.budget_seconds
        started = time.perf_counter()
        try:
            async with asyncio.timeout(budget):
                candidates = await self._candidates(chat, model)
                if budget is not None:
                    report.budget_seconds = max(0, budget - (time.perf_counter() - started))
                async with aclosing(
                    self.executor.execute(
                        chat.model_copy(update={"stream": False}),
                        candidates,
                        report,
                        context=context,
                        mock_failure=failure,
                    )
                ) as results:
                    provider_started()
                    response = await anext(results)
                    assert isinstance(response, NormalizedResponse)
                    try:
                        await anext(results)
                    except StopAsyncIteration:
                        pass
        except TimeoutError:
            raise RequestDeadlineExceeded() from None
        return response

    async def complete(
        self,
        chat: ChatRequest,
        mock_failure: str | None = None,
        *,
        context: AuthContext | None = None,
        accounting: RequestAccounting | None = None,
        report: ExecutionReport | None = None,
    ) -> NormalizedResponse:
        error: BaseException | None = None
        try:
            model, failure = self.resolve(chat, mock_failure, context, accounting)
            generation_snapshot = self._generation_snapshot(chat, model, context, accounting)
            await self._admit(chat, model, context, accounting, report)
            cached = await self._cached(
                chat, model, context, accounting, report, generation_snapshot
            )
            if cached is not None:
                return cached
            report = report if report is not None else ExecutionReport()
            report.primary_model = model.name
            if accounting is not None:
                accounting.execution = report
            deadline = time.perf_counter() + (
                report.budget_seconds
                if report.budget_seconds is not None
                else self.executor.settings.request_deadline_seconds
            )
            response = await self.execute_step(chat, model, context, report, failure)
            if accounting is not None and context is not None:
                response = await self.cascades.run(
                    self, chat, response, context, accounting, report, deadline
                )
            if accounting is not None:
                accounting.model = report.final_target
                if (
                    chat.model == "auto"
                    and accounting.route is not None
                    and report.final_target is not None
                ):
                    accounting.served_route = accounting.route.model_copy(
                        update={
                            "routed_tier": report.final_target.tier,
                            "routed_model": report.final_target.name,
                        }
                    )
                accounting.response(response)
            return response.model_copy(update={"model": chat.model})
        except BaseException as exc:
            error = exc
            raise
        finally:
            if accounting is not None:
                accounting.error = error
                if not accounting.defer_reconcile:
                    with anyio.CancelScope(shield=True):
                        await accounting.reconcile(error)
                if (
                    isinstance(error, GatewayError)
                    and error.code == "rate_limited"
                    and self.limits is not None
                    and not self.limits.sample_rejection(accounting.context.api_key_id)
                ):
                    accounting.finished = True
                if not accounting.defer_reconcile:
                    accounting.finish(error)

    async def stream(
        self,
        chat: ChatRequest,
        mock_failure: str | None = None,
        *,
        context: AuthContext | None = None,
        accounting: RequestAccounting | None = None,
        report: ExecutionReport | None = None,
    ) -> AsyncGenerator[NormalizedChunk, None]:
        error: BaseException | None = None
        try:
            if accounting is not None and context is not None:
                accounting.cascade_outcome = skip_reason(chat, context, accounting.cascade_control)
            model, failure = self.resolve(chat, mock_failure, context, accounting)
            generation_snapshot = self._generation_snapshot(chat, model, context, accounting)
            await self._admit(chat, model, context, accounting, report)
            cached = await self._cached(
                chat, model, context, accounting, report, generation_snapshot
            )
            if cached is not None:
                content = cached.choices[0].message.content or ""
                size = self.cache.settings.cache_stream_chunk_characters if self.cache else 64

                def hit_chunk(
                    choices: list[ChunkChoice], usage: Usage | None = None
                ) -> NormalizedChunk:
                    return NormalizedChunk(
                        id=cached.id,
                        created=cached.created,
                        model=chat.model,
                        choices=choices,
                        usage=usage,
                    )

                role = hit_chunk([ChunkChoice(delta=Delta(role="assistant"))])
                text_chunks = (
                    hit_chunk([ChunkChoice(delta=Delta(content=content[i : i + size]))])
                    for i in range(0, len(content), size)
                )
                stop = hit_chunk([ChunkChoice(delta=Delta(), finish_reason="stop")])
                usage = (
                    (hit_chunk([], cached.usage),)
                    if (chat.stream_options or {}).get("include_usage")
                    else ()
                )
                for cached_chunk in chain((role,), text_chunks, (stop,), usage):
                    if accounting is not None:
                        accounting.chunk(cached_chunk)
                    yield cached_chunk
                return
            report = report if report is not None else ExecutionReport()
            report.primary_model = model.name
            if accounting is not None:
                accounting.execution = report
            async with aclosing(
                self.executor.execute(
                    chat.model_copy(update={"stream": True}),
                    await self._candidates(chat, model),
                    report,
                    context=context,
                    mock_failure=failure,
                )
            ) as chunks:
                provider_started()
                async for chunk in chunks:
                    assert isinstance(chunk, NormalizedChunk)
                    if accounting is not None:
                        accounting.model = report.final_target
                        if (
                            chat.model == "auto"
                            and accounting.route is not None
                            and report.final_target is not None
                            and (accounting.served_route or accounting.route).routed_model
                            != report.final_target.name
                        ):
                            accounting.served_route = accounting.route.model_copy(
                                update={
                                    "routed_tier": report.final_target.tier,
                                    "routed_model": report.final_target.name,
                                }
                            )
                        accounting.chunk(chunk)
                    yield chunk.model_copy(update={"model": chat.model})
        except BaseException as exc:
            error = exc
            raise
        finally:
            if accounting is not None:
                accounting.error = error
                if not accounting.defer_reconcile:
                    with anyio.CancelScope(shield=True):
                        await accounting.reconcile(error)
                if (
                    isinstance(error, GatewayError)
                    and error.code == "rate_limited"
                    and self.limits is not None
                    and not self.limits.sample_rejection(accounting.context.api_key_id)
                ):
                    accounting.finished = True
                if not accounting.defer_finish:
                    accounting.finish(error)
