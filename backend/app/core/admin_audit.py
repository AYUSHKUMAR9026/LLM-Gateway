"""Audit authenticated administrative mutations without reading request bodies."""

from uuid import UUID

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.db.models import AdminAuditLog


class AdminAuditMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if (
            scope["type"] != "http"
            or not scope["path"].startswith(("/admin/", "/auth/admin/"))
            or scope["method"] not in {"POST", "PUT", "PATCH", "DELETE"}
        ):
            await self.app(scope, receive, send)
            return

        async def audited_send(message: Message) -> None:
            state = scope.get("state", {})
            if message["type"] == "http.response.start" and "admin_actor" in state:
                route = scope.get("route")
                # Route templates prevent untrusted path text entering action/target fields.
                template = getattr(route, "path", "/admin/unknown")
                params = scope.get("path_params", {})
                target = next((str(v) for v in params.values()), None)
                tenant = params.get("tenant_id")
                if tenant is None and template.startswith("/admin/tenants/"):
                    tenant = params.get("identity")
                try:
                    tenant_id = UUID(str(tenant)) if tenant is not None else None
                except ValueError:
                    tenant_id = None
                headers = dict(scope.get("headers", []))
                reason = headers.get(b"x-admin-reason", b"").decode("utf-8", errors="replace")[:500]
                async with scope["app"].state.database.sessions.begin() as db:
                    db.add(
                        AdminAuditLog(
                            actor=state["admin_actor"],
                            actor_type=state["admin_actor_type"],
                            action=scope["method"] + " " + template,
                            target_type=template.split("/")[2],
                            target_id=target,
                            tenant_id=tenant_id,
                            reason=reason or None,
                            ip=scope["client"][0] if scope.get("client") else None,
                            request_id=state.get("request_id", "unknown"),
                            outcome="success" if message["status"] < 400 else "error",
                        )
                    )
            await send(message)

        await self.app(scope, receive, audited_send)
