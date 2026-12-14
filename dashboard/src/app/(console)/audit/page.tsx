import { AuditView } from "@/components/audit-view";
import { Heading, Panel, type Query } from "@/components/views";

export default async function Audit({ searchParams }: { searchParams: Promise<Query> }) {
  return <div className="stack"><Heading title="Audit" /><Panel title="Admin activity">
    <AuditView query={await searchParams} />
  </Panel></div>;
}
