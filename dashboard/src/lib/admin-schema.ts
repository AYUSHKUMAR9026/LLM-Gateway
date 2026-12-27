import { z } from "zod";
import { reasonSchema } from "./auth-schema";

const name = z.string().trim().min(1, "Enter a name.").max(200);
const id = z.uuid();
const tier = z.enum(["small", "medium", "powerful"]);
const policy = z.enum(["cost", "balanced", "quality"]);
const amount = z.string().trim().regex(/^\d+(?:\.\d{1,8})?$/, "Enter a non-negative amount with up to eight decimal places.");
const integer = (min: number, max: number) => z.union([z.string().trim().regex(/^\d+$/, "Enter a whole number."), z.number()]).transform(Number).pipe(z.number().int().min(min).max(max));
const ratio = z.union([amount, z.number()]).transform(Number).pipe(z.number().min(0).max(1));
const nullable = <S extends z.ZodType>(schema: S) => z.union([z.literal("").transform(() => null), z.null(), schema]);
const confirmation = { reason: reasonSchema };
const keep = <S extends z.ZodType>(schema: S) => z.union([z.literal("").transform(() => undefined), schema]).optional();
const message = z.string().trim().min(1, "Enter a sample message.").max(20000);

const originalRequest = z.looseObject({
  model: z.string().trim().min(1).max(200),
  stream: z.boolean().default(false),
  messages: z.array(z.looseObject({
    role: z.enum(["system", "developer", "user", "assistant", "tool"]),
    content: z.union([z.string(), z.array(z.record(z.string(), z.unknown())), z.null()]),
  })).min(1).max(1000),
});

export const adminSchemas = {
  customerStatus: z.object({ id, status: z.enum(["active", "suspended"]), ...confirmation }),
  customerProviderDisable: z.object({ tenant: id, id, ...confirmation }),
  customerPolicy: z.object({ tenant: id, ...confirmation,
    policy: z.string().transform((value, context) => {
      try { return JSON.parse(value) as unknown; }
      catch { context.addIssue({ code: "custom", message: "Enter valid policy JSON." }); return z.NEVER; }
    }).pipe(z.object({
      byok_allowed_providers: z.array(z.enum(["openai", "gemini", "groq"])).nullable().optional(),
      byok_allowed_models: z.array(z.string()).nullable().optional(),
      byok_max_rpm: z.number().int().positive().nullable().optional(),
      byok_max_tpm: z.number().int().positive().nullable().optional(),
      byok_max_connections: z.number().int().positive().nullable().optional(),
      byok_max_api_keys: z.number().int().positive().nullable().optional(),
      byok_max_concurrent: z.number().int().positive().nullable().optional(),
      cache_max_ttl_seconds: z.number().int().positive().nullable().optional(),
      byok_semantic_serving_enabled: z.boolean().nullable().optional(),
      byok_playground_enabled: z.boolean().nullable().optional(),
    }).strict()),
  }),
  tenant: z.object({ name, slug: z.string().trim().regex(/^[a-z0-9]+(?:-[a-z0-9]+)*$/, "Use lowercase letters, numbers and single hyphens.").max(100) }),
  key: z.object({ id, name }),
  revoke: z.object({ id, ...confirmation }),
  limits: z.object({ id, rpm_limit: nullable(integer(0, 1e9)), tpm_limit: nullable(integer(0, 1e9)) }),
  budget: z.object({
    id, monthly_budget: nullable(amount), enforcement: z.enum(["soft", "hard"]),
    warn_thresholds: z.string().transform((value) => value.trim() ? value.split(",").map((part) => part.trim()) : [])
      .pipe(z.array(z.string().regex(/^\d+$/, "Use whole percentages.").transform(Number).pipe(z.number().int().min(1).max(100))).max(100)),
  }),
  cache: z.object({
    id, mode: z.enum(["off", "exact", "semantic", "semantic_shadow"]), scope: z.enum(["tenant", "user"]),
    ttl: nullable(integer(1, 31536000)), threshold: nullable(ratio.refine((value) => value >= .5, "Use a threshold between 0.5 and 1.")),
    force: z.boolean().default(false), reason: z.union([z.literal(""), reasonSchema]).optional(),
  }).refine((value) => !value.force || Boolean(value.reason), { path: ["reason"], message: "Enter a reason before forcing a threshold." }),
  invalidate: z.object({
    id, ...confirmation, scope: z.enum(["tenant", "model", "tag", "request"]),
    model: z.string().trim().max(200), tag: z.string().trim().max(64),
    request_json: z.string().max(250000).transform((value, context) => {
      if (!value.trim()) return undefined;
      try { return JSON.parse(value) as unknown; }
      catch {
        context.addIssue({ code: "custom", message: "Enter valid JSON for the original request." });
        return z.NEVER;
      }
    }).pipe(originalRequest.optional()),
    cache_tags: z.string().trim().max(512).regex(/^[A-Za-z0-9._:, -]*$/, "Enter comma-separated cache tags."),
    route_policy: z.union([z.literal(""), policy]),
    tier_hint: z.union([z.literal(""), tier]),
    cascade_control: z.enum(["", "off"]),
    scope_user_id: z.string().trim().max(256),
  }).superRefine((value, ctx) => {
    if (value.scope === "model" && !value.model) {
      ctx.addIssue({ code: "custom", path: ["model"], message: "Enter the model alias." });
    }
    if (value.scope === "tag" && !/^[A-Za-z0-9._:-]{1,64}$/.test(value.tag)) {
      ctx.addIssue({ code: "custom", path: ["tag"], message: "Enter a valid cache tag." });
    }
    if (value.scope === "request" && !value.request_json) {
      ctx.addIssue({ code: "custom", path: ["request_json"], message: "Enter the original request JSON." });
    }
  }),
  routing: z.object({ id, mode: z.enum(["off", "shadow", "on"]), policy, default_tier: tier, engine: z.enum(["rules", "ml"]) }),
  quality: z.object({
    id, cascade_mode: keep(z.enum(["off", "shadow", "on"])), cascade_max_escalations: keep(integer(0, 2)),
    on_uncertain: keep(z.enum(["accept", "escalate", "judge"])), judge_mode: keep(z.enum(["off", "uncertain", "sampled"])),
    judge_model: keep(z.string().trim().min(1).max(200)), judge_sample_rate: keep(ratio),
    judge_max_per_minute: keep(integer(0, 1000)), judge_timeout: keep(z.union([amount, z.number()]).transform(Number).pipe(z.number().positive().max(60))),
    quality_sampling_rate: keep(ratio), cascade_adaptive_bypass: keep(z.enum(["true", "false"]).transform((value) => value === "true")),
  }),
  simulate: z.object({ id, message, policy: z.union([z.literal(""), policy]) }),
  deployment: z.object({
    id: z.string().min(1).max(180).regex(/^[A-Za-z0-9_.:-]+$/),
    action: z.enum(["disable", "enable", "reset-circuit"]), ...confirmation,
  }),
};
