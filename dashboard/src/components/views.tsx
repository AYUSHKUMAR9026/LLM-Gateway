import Link from "next/link";
import type { ReactNode } from "react";
import { display, timestamp } from "@/lib/format";
import type { components } from "@/lib/openapi";

export type Query = { [key: string]: string | string[] | undefined };
export function value(query: Query, key: string) {
  const entry = query[key];
  return typeof entry === "string" ? entry.trim() || undefined : undefined;
}
export function withQuery(path: string, query: Query, updates: Record<string, string | null>) {
  const params = new URLSearchParams();
  for (const [key, entry] of Object.entries(query)) if (typeof entry === "string" && entry) params.set(key, entry);
  for (const [key, entry] of Object.entries(updates)) if (entry) params.set(key, entry); else params.delete(key);
  return params.size ? `${path}?${params.toString()}` : path;
}

export function Heading({ title, children }: { title: string; children?: ReactNode }) {
  return <header className="page-heading"><h1>{title}</h1>{children}</header>;
}
export function Panel({ title, children }: { title: string; children: ReactNode }) {
  return <section className="panel stack"><h2>{title}</h2>{children}</section>;
}
export function Empty({ children = "No records found." }: { children?: ReactNode }) {
  return <p className="empty">{children}</p>;
}

export function BrowserRange({ window }: { window: components["schemas"]["BrowserWindow"] }) {
  const { start, end, timezone } = window;
  if (start && end) return <p className="muted">From {timestamp(start)} to {timestamp(end)} {timezone}</p>;
  if (start) return <p className="muted">From {timestamp(start)} {timezone}</p>;
  if (end) return <p className="muted">Before {timestamp(end)} {timezone}</p>;
  return <p className="muted">All dates</p>;
}
export function Table({ caption, columns, rows }: { caption: string; columns: string[]; rows: { id: string; cells: ReactNode[] }[] }) {
  if (!rows.length) return <Empty>No records found for {caption.toLowerCase()}.</Empty>;
  return <div className="table-wrap"><table>
    <caption className="sr-only">{caption}</caption>
    <thead><tr>{columns.map((column) => <th scope="col" key={column}>{column}</th>)}</tr></thead>
    <tbody>{rows.map(({ id, cells }) => <tr key={id}>{cells.map((cell, index) => <td key={index}>{cell ?? "—"}</td>)}</tr>)}</tbody>
  </table></div>;
}
export function Facts({ items }: { items: Record<string, unknown> }) {
  return <dl className="facts">{Object.entries(items).map(([key, item]) =>
    <div key={key}><dt>{key.replaceAll("_", " ")}</dt><dd>{display(item)}</dd></div>
  )}</dl>;
}
export function DataDetails({ value, depth = 0 }: { value: unknown; depth?: number }) {
  if (value == null || depth >= 7) return <span>—</span>;
  if (Array.isArray(value)) return value.length
    ? <ul className="detail-list">{value.map((item, index) => <li key={index}><DataDetails value={item} depth={depth + 1} /></li>)}</ul>
    : <Empty>No entries.</Empty>;
  if (typeof value === "object") {
    const entries = Object.entries(value);
    return entries.length ? <dl className="facts">{entries.map(([key, item]) => <div key={key}>
      <dt>{key.replaceAll("_", " ")}</dt><dd><DataDetails value={item} depth={depth + 1} /></dd>
    </div>)}</dl> : <Empty>No entries.</Empty>;
  }
  return <span>{display(value)}</span>;
}
export function Pager({ path, query, next }: { path: string; query: Query; next: string | null | undefined }) {
  const current = value(query, "cursor");
  return (current || next) && <nav className="actions" aria-label="Results pages">
    {current && <Link className="button secondary" href={withQuery(path, query, { cursor: null, detail: null })}>First page</Link>}
    {next && <Link className="button secondary" href={withQuery(path, query, { cursor: next, detail: null })}>Next page</Link>}
  </nav>;
}
export function Filters({ path, query, fields, fixed }: {
  path: string; query: Query; fields: Array<{ name: string; label: string; type?: string }>; fixed?: Record<string, string>;
}) {
  return <form className="filters" action={path}>
    {fixed && Object.entries(fixed).map(([key, entry]) => <input key={key} type="hidden" name={key} value={entry} />)}
    {fields.map(({ name, label, type }) => <label key={name}>{label}
      <input name={name} type={type ?? "text"} defaultValue={value(query, name)} />
    </label>)}
    <div className="actions"><button>Apply filters</button><Link href={withQuery(path, {}, fixed ?? {})}>Clear</Link></div>
  </form>;
}
