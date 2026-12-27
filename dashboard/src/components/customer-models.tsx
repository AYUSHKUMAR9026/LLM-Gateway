"use client";

import { useState, type FormEvent } from "react";
import { useRouter } from "next/navigation";
import { customerMutation } from "@/lib/customer-mutate";
import type { components } from "@/lib/openapi";

type Model = components["schemas"]["ModelView"];
type Settings = components["schemas"]["WorkspaceSettings-Output"];

export function CustomerModels({ models, settings, emptyReason, stale, embeddingAvailable, semanticEnabled }: { models: Model[]; settings: Settings; emptyReason: string; stale: string[]; embeddingAvailable: boolean; semanticEnabled: boolean }) {
  const router = useRouter();
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");
  const [pending, setPending] = useState(false);
  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const data = new FormData(event.currentTarget);
    setPending(true); setError(""); setNotice("");
    try {
      await customerMutation("settings", "PUT", {
        allowed_models: data.getAll("allowed_models"), routing_mode: data.get("routing_mode"),
        byok_default_model: data.get("byok_default_model") || null,
        byok_fallback_models: data.get("registry_fallbacks") === "on" ? null : data.getAll("byok_fallback_models"),
        routing_policy: data.get("routing_policy"), routing_default_tier: data.get("routing_default_tier"),
        cache_mode: data.get("cache_mode"), similarity_threshold: data.get("similarity_threshold") || null, cache_ttl_seconds: Number(data.get("cache_ttl_seconds")),
        cache_scope: data.get("cache_scope"), freshness_policy: data.get("freshness_policy"),
        cascade_mode: data.get("cascade_mode"), cascade_max_escalations: Number(data.get("cascade_max_escalations")),
        rpm_limit: Number(data.get("rpm_limit")), tpm_limit: Number(data.get("tpm_limit")),
        monthly_budget: data.get("monthly_budget") || null, budget_enforcement: data.get("budget_enforcement"),
        budget_warn_thresholds: String(data.get("budget_warn_thresholds") ?? "").split(",").filter(Boolean).map(Number),
      });
      setNotice("Workspace settings saved."); router.refresh();
    } catch (error) { setError(error instanceof Error ? error.message : "Unable to save settings."); }
    finally { setPending(false); }
  }
  return <form className="stack" onSubmit={submit}>
    <section className="panel stack"><h2>Eligible models</h2>
      {stale.length > 0 && <p className="notice">Previously selected models are unavailable: {stale.join(", ")}. Select eligible models and save to reconcile your settings.</p>}
      {models.length ? models.map(model => <label key={model.name}><span><input type="checkbox" name="allowed_models" value={model.name} defaultChecked={model.enabled} /> {model.name}</span>
        <small>{model.tier} · {model.context_window} token context · ${model.input_price_per_1m} input / ${model.output_price_per_1m} output per million tokens</small></label>) : <p className="empty">{emptyReason}</p>}
    </section>
    <div className="grid-two"><section className="panel stack"><h2>Routing and quality</h2>
      <label>Default playground model<select name="byok_default_model" defaultValue={models.some(model => model.name === settings.byok_default_model) ? settings.byok_default_model ?? "" : ""}>
        <option value="">No preference</option>{models.map(model => <option key={model.name}>{model.name}</option>)}
      </select></label>
      <label><span><input type="checkbox" name="registry_fallbacks" defaultChecked={settings.byok_fallback_models == null} /> Use eligible registry fallbacks</span></label>
      <fieldset><legend>Restrict fallback models</legend>{models.map(model => <label key={model.name}>
        <span><input type="checkbox" name="byok_fallback_models" value={model.name} defaultChecked={settings.byok_fallback_models?.includes(model.name)} /> {model.name}</span>
      </label>)}</fieldset>
      <small>Fallback restrictions apply when registry fallbacks are unchecked. Only enabled models in the configured fallback chain are eligible.</small>
      <label>Automatic routing<select name="routing_mode" defaultValue={settings.routing_mode}><option value="off">Off</option><option value="on">On</option></select></label>
      <label>Policy<select name="routing_policy" defaultValue={settings.routing_policy}><option>balanced</option><option>cost</option><option>quality</option></select></label>
      <label>Default tier<select name="routing_default_tier" defaultValue={settings.routing_default_tier}><option>small</option><option>medium</option><option>powerful</option></select></label>
      <label>Quality cascade<select name="cascade_mode" defaultValue={settings.cascade_mode}><option>off</option><option>on</option></select></label>
      <label>Maximum escalations<input name="cascade_max_escalations" type="number" min={0} max={2} defaultValue={settings.cascade_max_escalations} /></label>
      <small>Quality checks are heuristic and do not guarantee factual accuracy.</small>
    </section><section className="panel stack"><h2>Cache and budget</h2>
      <label>Cache mode<select name="cache_mode" defaultValue={settings.cache_mode}><option value="off">Off</option><option value="exact">Exact (recommended)</option><option value="semantic_shadow" disabled={!embeddingAvailable && settings.cache_mode !== "semantic_shadow"}>Exact + semantic shadow</option><option value="semantic" disabled={(!embeddingAvailable || !semanticEnabled) && settings.cache_mode !== "semantic"}>Exact + semantic (experimental)</option></select></label>
      <small>Semantic caching can reuse answers to equivalent questions. Matching is experimental and can make mistakes. Enable or disable it for your workspace at any time.</small>
      {!semanticEnabled && <p className="notice">Semantic serving is temporarily suspended platform-wide. Saved preferences are retained.</p>}
      {!embeddingAvailable && <p className="notice">Local embeddings are currently unavailable.</p>}
      <label>Vector similarity threshold<input name="similarity_threshold" type="number" min={0.95} max={1} step={0.01} defaultValue={settings.similarity_threshold ?? ""} placeholder="Platform minimum (0.95)" /><small>Verified equivalence uses a separate deterministic check.</small></label>
      <label>Cache scope<select name="cache_scope" defaultValue={settings.cache_scope}><option>tenant</option><option>user</option></select></label>
      <label>Freshness policy<select name="freshness_policy" defaultValue={settings.freshness_policy}><option>standard</option><option>strict</option></select></label>
      <label>Cache TTL (seconds)<input name="cache_ttl_seconds" type="number" min={1} defaultValue={settings.cache_ttl_seconds} /></label>
      <label>Requests per minute<input name="rpm_limit" type="number" min={1} defaultValue={settings.rpm_limit} /></label>
      <label>Tokens per minute<input name="tpm_limit" type="number" min={1} defaultValue={settings.tpm_limit} /></label>
      <label>Monthly budget threshold (USD)<input name="monthly_budget" type="number" min={0} step="0.01" defaultValue={settings.monthly_budget ?? ""} /></label>
      <label>Budget enforcement<select name="budget_enforcement" defaultValue={settings.budget_enforcement}><option>soft</option><option>hard</option></select></label>
      <label>Budget warning thresholds (%)<input name="budget_warn_thresholds" defaultValue={settings.budget_warn_thresholds?.join(",")} placeholder="80,95" /></label>
      <small>Accounted charges are estimates. The budget threshold cannot guarantee a provider invoice limit.</small>
    </section></div>
    {notice && <p className="notice" role="status">{notice}</p>}{error && <p className="notice error" role="alert">{error}</p>}
    <button disabled={pending}>Save settings</button>
  </form>;
}
