import { ActionForm } from "@/components/action-form";
import { Heading, Panel, Table } from "@/components/views";
import { adminGateway, unwrap } from "@/lib/gateway";
import { date, isFuture } from "@/lib/format";

export default async function Account() {
  const client = await adminGateway();
  const sessions = await unwrap(client.GET("/auth/admin/sessions"));
  return <div className="stack">
    <Heading title="Account" />
    <div className="grid-two">
      <Panel title="Change password">
        <ActionForm action="change-password" label="Change password" confirm="Changing your password signs out every session." fields={[
          { name: "current_password", label: "Current password", type: "password", required: true },
          { name: "new_password", label: "New password", type: "password", required: true, help: "Use a minimum of 12 characters." },
        ]} />
      </Panel>
      <Panel title="Active sessions"><Table caption="Active sessions" columns={["Session", "Browser", "Last active (UTC)", "Expires (UTC)", "Action"]} rows={
        sessions.filter((session) => !session.revoked_at && isFuture(session.expires_at)).map((session) => ({ id: session.id, cells: [
          session.current ? "Current session" : session.ip ?? "Other session",
          <span key={`browser-${session.id}`} className="session-agent">{session.user_agent || "Unknown browser"}</span>,
          date(session.last_used_at), date(session.expires_at),
          session.current ? "Current" : <ActionForm key={session.id} action="revoke-session" label="Revoke session" compact fixed={{ id: session.id }} confirm="Revoke access for this session?" />,
        ] }))
      } /></Panel>
    </div>
  </div>;
}
