import { NextRequest, NextResponse } from "next/server";
import { z } from "zod";
import { adminSchemas } from "@/lib/admin-schema";
import { sessionCookie } from "@/lib/cookies";
import { gateway, GatewayError, successful } from "@/lib/gateway";
import { trustedMutation } from "@/lib/security";

export async function POST(request: NextRequest, { params }: { params: Promise<{ action: string }> }) {
  if (!trustedMutation(request)) return NextResponse.json({ message: "Request verification failed. Reload and try again." }, { status: 403 });
  const token = request.cookies.get(sessionCookie)?.value;
  if (!token) return NextResponse.json({ message: "Your session has expired." }, { status: 401 });
  try {
    const { action } = await params;
    const raw: unknown = await request.json();
    const client = gateway(token);
    switch (action) {
      case "customerStatus": {
        const { id, status, reason } = adminSchemas.customerStatus.parse(raw);
        successful(await gateway(token, reason).PATCH("/admin/customers/{customer_id}/status", {
          params: { path: { customer_id: id } }, body: { status },
        }));
        break;
      }
      case "customerProviderDisable": {
        const { tenant, id, reason } = adminSchemas.customerProviderDisable.parse(raw);
        successful(await gateway(token, reason).POST("/admin/customers/{tenant_id}/providers/{connection_id}/disable", {
          params: { path: { tenant_id: tenant, connection_id: id } },
        }));
        break;
      }
      case "customerPolicy": {
        const { tenant, policy, reason } = adminSchemas.customerPolicy.parse(raw);
        successful(await gateway(token, reason).PUT("/admin/customers/{tenant_id}/policy", {
          params: { path: { tenant_id: tenant } }, body: policy,
        }));
        break;
      }
      case "tenant": {
        const result = successful(await client.POST("/admin/tenants", { body: adminSchemas.tenant.parse(raw) }));
        return NextResponse.json({ id: result.id });
      }
      case "key": {
        const { id, name } = adminSchemas.key.parse(raw);
        const result = successful(await client.POST("/admin/tenants/{tenant_id}/keys", {
          params: { path: { tenant_id: id } }, body: { name },
        }));
        return NextResponse.json({ key: result.key });
      }
      case "revoke": {
        const { id, reason } = adminSchemas.revoke.parse(raw);
        successful(await gateway(token, reason).POST("/admin/keys/{key_id}/revoke", {
          params: { path: { key_id: id } },
        }));
        break;
      }
      case "limits": {
        const { id, ...body } = adminSchemas.limits.parse(raw);
        successful(await client.PUT("/admin/tenants/{identity}/rate-limits", { params: { path: { identity: id } }, body }));
        break;
      }
      case "budget": {
        const { id, ...body } = adminSchemas.budget.parse(raw);
        successful(await client.PUT("/admin/tenants/{identity}/budget", { params: { path: { identity: id } }, body }));
        break;
      }
      case "cache": {
        const { id, reason, ttl, threshold, ...rest } = adminSchemas.cache.parse(raw);
        successful(await gateway(token, reason).PATCH("/admin/tenants/{tenant_id}/cache", {
          params: { path: { tenant_id: id } }, body: { ...rest, ttl, threshold },
        }));
        break;
      }
      case "invalidate": {
        const { id, reason, scope, tag, model, request_json, scope_user_id, cache_tags, route_policy, tier_hint, cascade_control } = adminSchemas.invalidate.parse(raw);
        successful(await gateway(token, reason).POST("/admin/cache/invalidate", {
          headers: scope === "request" ? {
            "X-Gateway-Cache-Tags": cache_tags, "X-Gateway-Route-Policy": route_policy,
            "X-Gateway-Route-Tier": tier_hint, "X-Gateway-Cascade-Control": cascade_control,
          } : undefined,
          body: {
          tenant_id: id, scope, reason,
          ...(scope === "tag" && { tag }),
          ...(scope === "model" && { model }),
          ...(scope === "request" && {
            request: request_json,
            ...(scope_user_id && { scope_user_id }),
          }),
        } }));
        break;
      }
      case "routing": {
        const { id, ...body } = adminSchemas.routing.parse(raw);
        successful(await client.PATCH("/admin/tenants/{tenant_id}/routing", { params: { path: { tenant_id: id } }, body }));
        break;
      }
      case "quality": {
        const { id, ...body } = adminSchemas.quality.parse(raw);
        successful(await client.PATCH("/admin/tenants/{tenant_id}/quality", { params: { path: { tenant_id: id } }, body }));
        break;
      }
      case "simulate": {
        const { id, message, policy } = adminSchemas.simulate.parse(raw);
        const result = successful(await client.POST("/admin/routing/simulate", {
          body: { tenant_id: id, messages: [{ role: "user", content: message }], policy: policy || null },
        }));
        return NextResponse.json(result);
      }
      case "deployment": {
        const { id, action, reason } = adminSchemas.deployment.parse(raw);
        successful(await gateway(token, reason).POST("/admin/deployments/{deployment_id}/{action}", {
          params: { path: { deployment_id: id, action } },
        }));
        break;
      }
      default:
        return NextResponse.json({ message: "Action not found." }, { status: 404 });
    }
    return NextResponse.json({ ok: true });
  } catch (error) {
    const status = error instanceof GatewayError ? error.status :
      error instanceof z.ZodError || error instanceof SyntaxError ? 400 : 500;
    const message = error instanceof GatewayError ? error.message :
      error instanceof z.ZodError ? error.issues[0]?.message : "Unable to complete this action.";
    return NextResponse.json({ message }, { status });
  }
}
