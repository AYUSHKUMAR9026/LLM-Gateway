import { ActionForm } from "@/components/action-form";
import { adminGateway, unwrap } from "@/lib/gateway";

export default async function CustomerProviders({ params }: { params: Promise<{ tenant: string }> }) {
  const { tenant } = await params;
  const client = await adminGateway();
  const [connections, policy] = await Promise.all([
    unwrap(client.GET("/admin/customers/{tenant_id}/providers", { params: { path: { tenant_id: tenant } } })),
    unwrap(client.GET("/admin/customers/{tenant_id}/policy", { params: { path: { tenant_id: tenant } } })),
  ]);
  const editablePolicy = { ...policy };
  delete editablePolicy.byok_semantic_serving_enabled;
  return <div className="stack"><h1>Customer provider connections</h1><section className="panel stack">
    {connections.length === 0 ? <p className="empty">No connections.</p> : <div className="table-wrap"><table><thead><tr><th>Provider</th><th>Connection</th><th>Credential mask</th><th>Status</th><th>Action</th></tr></thead><tbody>
      {connections.map(row => <tr key={row.id}><td>{row.provider}</td><td>{row.display_name}</td><td>{row.masked_key}</td><td>{row.status} · {row.platform_disabled ? "Platform disabled" : row.enabled ? "Enabled" : "Disabled"}</td><td>
        {!row.platform_disabled && <ActionForm action="customerProviderDisable" compact label="Disable" fixed={{ tenant, id: row.id }} confirm="Disable this provider connection?" />}
      </td></tr>)}
    </tbody></table></div>}
  </section><section className="panel stack"><h2>Workspace policy</h2>
    <p>Optional restrictions can narrow platform provider/model allowlists, rate and resource ceilings, cache TTL, and playground access. Use null to inherit the platform setting.</p>
    <ActionForm action="customerPolicy" label="Save policy" fixed={{ tenant }} confirm="Apply these workspace restrictions?"
      fields={[{ name: "policy", label: "Policy settings (JSON)", type: "textarea", required: true, value: JSON.stringify(editablePolicy, null, 2) }]} />
  </section></div>;
}
