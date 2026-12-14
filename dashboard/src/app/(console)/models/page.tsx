import { ActionForm } from "@/components/action-form";
import { Empty, Heading, Panel, Table } from "@/components/views";
import { display, money } from "@/lib/format";
import { adminGateway, unwrap } from "@/lib/gateway";
import { registry } from "@/lib/registry";

export default async function Models() {
  const client = await adminGateway();
  const [models, deployments] = await Promise.all([registry(), unwrap(client.GET("/admin/deployments"))]);
  return <div className="stack">
    <Heading title="Models and Providers" />
    <Panel title="Model registry">
      <p className="muted">Edit <code>backend/models.yaml</code> for model configuration. Update provider credentials in the gateway environment and restart the API.</p>
      {models ? <Table caption="Models" columns={["Model", "Tier", "Input / 1M", "Output / 1M", "Tools", "JSON mode", "Context", "Configured"]} rows={
        models.map((model) => ({ id: model.name, cells: [
          model.name, model.tier, money(model.input_price_per_1m), money(model.output_price_per_1m),
          display(model.supports_tools ?? false), display(model.supports_json_mode ?? false),
          display(model.context_window), model.enabled === false ? "Disabled" : "Enabled",
        ] }))
      } /> : <Empty>The model configuration file is unavailable to the dashboard.</Empty>}
    </Panel>
    <Panel title="Live deployments">
      <Table caption="Provider deployments" columns={["Deployment", "Provider", "Model", "Weight", "State", "Circuit", "Runtime action"]} rows={
        deployments.map((row, index) => {
          const id = display(row.id);
          return { id: `${id}-${index}`, cells: [
            id, display(row.provider), display(row.model), display(row.weight),
            row.disabled || row.enabled === false ? "Disabled" : row.available === false ? "Unavailable" : "Available",
            display(row.circuit_state ?? row.circuit),
            <ActionForm key={`${id}-${String(row.disabled)}`} action="deployment" label="Apply action" fixed={{ id }} compact
              confirm={`Apply the selected action to deployment “${id}”?`}
              fields={[{ name: "action", label: `Action for ${id}`, options: [
                [row.disabled ? "enable" : "disable", row.disabled ? "Enable" : "Disable"], ["reset-circuit", "Reset circuit"],
              ] }]} />,
          ] };
        })
      } />
    </Panel>
  </div>;
}
