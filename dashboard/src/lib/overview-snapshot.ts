import "server-only";
import { adminGateway, adminIdentity, unwrap } from "./gateway";
import { hourRange } from "./format";

export function rangePreset(value: string | undefined) {
  return value === "7d" || value === "30d" ? value : "24h";
}

type Range = ReturnType<typeof rangePreset>;

async function load(client: Awaited<ReturnType<typeof adminGateway>>, range: Range) {
  const { interval, ...query } = hourRange(range);
  return Promise.all([
    unwrap(client.GET("/admin/overview", { params: { query } })),
    unwrap(client.GET("/admin/timeseries", { params: { query: { ...query, interval, metric: "requests" } } })),
    unwrap(client.GET("/admin/timeseries", { params: { query: { ...query, interval, metric: "cost" } } })),
    unwrap(client.GET("/admin/distribution", { params: { query: { ...query, by: "model", limit: 12 } } })),
    unwrap(client.GET("/admin/distribution", { params: { query: { ...query, by: "tier", limit: 12 } } })),
    unwrap(client.GET("/admin/distribution", { params: { query: { ...query, by: "cache_status", limit: 12 } } })),
    unwrap(client.GET("/admin/deployments")),
  ]);
}

const snapshots = new Map<Range, {
  expires: number;
  pending?: ReturnType<typeof load>;
  value?: Awaited<ReturnType<typeof load>>;
}>();

export async function overviewSnapshot(range: Range) {
  // A shared snapshot contains only the same gateway-wide view shown to every admin.
  // Authenticate on every render, including when the snapshot is warm.
  const [client] = await Promise.all([adminGateway(), adminIdentity()]);
  const entry = snapshots.get(range);
  if (entry?.value && entry.expires > Date.now()) return entry.value;
  if (entry?.pending) {
    try {
      return await entry.pending;
    } catch {
      // Recover with this request's session if the initial reader lost access.
      return load(client, range);
    }
  }
  const pending = load(client, range);
  snapshots.set(range, { expires: 0, pending });
  try {
    const value = await pending;
    snapshots.set(range, { value, expires: Date.now() + 10000 });
    return value;
  } catch (error) {
    snapshots.delete(range);
    throw error;
  }
}
