"use client";

import { Bar, BarChart, CartesianGrid, Line, LineChart, ResponsiveContainer, XAxis, YAxis } from "recharts";
import { date, number } from "@/lib/format";
import type { components } from "@/lib/openapi";

export type Point = { label: string; value: number | null };

type ChartProps = {
  title: string;
  points: Point[];
  range: Pick<components["schemas"]["AnalyticsWindow"], "start" | "end" | "timezone">;
  mode?: "line" | "bar";
  unit?: string;
};

export function Chart({ title, points, range, mode = "line", unit }: ChartProps) {
  const rangeLabel = `${date(range.start)} to ${date(range.end)} ${range.timezone}`;
  const available = points.filter((point) => point.value !== null);
  if (!available.length) return <>
    <p className="muted">{rangeLabel}</p>
    <p className="empty">No data for {title.toLowerCase()} in this range.</p>
  </>;
  const axis = <XAxis dataKey="label" tick={{ fontSize: 11, fill: "#43566b" }} minTickGap={18} />;
  const yAxis = <YAxis width={54} tick={{ fontSize: 11, fill: "#43566b" }} />;
  const grid = <CartesianGrid stroke="#dbe3ec" vertical={false} />;
  return <figure className="stack">
    <div className="chart" aria-hidden="true">
      <ResponsiveContainer width="100%" height="100%" initialDimension={{ width: 480, height: 230 }}>
        {mode === "bar" ? <BarChart data={points} accessibilityLayer={false}>{grid}{axis}{yAxis}
          <Bar dataKey="value" fill="#18796a" radius={[4, 4, 0, 0]} isAnimationActive={false} />
        </BarChart> : <LineChart data={points} accessibilityLayer={false}>{grid}{axis}{yAxis}
          <Line dataKey="value" stroke="#18796a" strokeWidth={2} dot={points.length < 3} isAnimationActive={false} />
        </LineChart>}
      </ResponsiveContainer>
    </div>
    <figcaption>{rangeLabel} · {available.length} data points{unit ? ` · ${unit}` : ""}</figcaption>
    <details><summary>View chart data</summary><div className="table-wrap"><table>
      <caption>{title} · {rangeLabel}</caption><thead><tr><th scope="col">Bucket</th><th scope="col">Value</th></tr></thead>
      <tbody>{points.map(({ label, value }, index) => <tr key={index}><td>{label}</td><td>{number(value)}</td></tr>)}</tbody>
    </table></div></details>
  </figure>;
}
