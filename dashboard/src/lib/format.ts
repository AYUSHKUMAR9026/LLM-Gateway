const decimal = new Intl.NumberFormat("en-US", { maximumFractionDigits: 2 });
const usd = new Intl.NumberFormat("en-US", { style: "currency", currency: "USD", maximumFractionDigits: 6 });
const utc = new Intl.DateTimeFormat("en-GB", { dateStyle: "medium", timeStyle: "short", timeZone: "UTC" });
const utcWithSeconds = new Intl.DateTimeFormat("en-GB", { dateStyle: "medium", timeStyle: "medium", timeZone: "UTC" });

export function number(value: number | string | null | undefined) {
  return value == null || value === "" || !Number.isFinite(Number(value)) ? "—" : decimal.format(Number(value));
}
export function money(value: number | string | null | undefined) {
  return value == null || value === "" || !Number.isFinite(Number(value)) ? "—" : usd.format(Number(value));
}
export function percent(value: number | null | undefined, factor = 100) {
  return value == null || !Number.isFinite(value) ? "—" : `${number(value * factor)}%`;
}
export function date(value: string | null | undefined) {
  return !value || Number.isNaN(Date.parse(value)) ? "—" : utc.format(new Date(value));
}
export function timestamp(value: string) {
  return utcWithSeconds.format(new Date(value));
}
export function display(value: unknown): string {
  if (value == null) return "—";
  if (typeof value === "boolean") return value ? "Yes" : "No";
  if (typeof value === "string" || typeof value === "number") return String(value);
  if (Array.isArray(value) && value.every((item) => typeof item === "string")) return value.join(", ") || "—";
  return "—";
}
export function hourRange(preset?: string, time = Date.now()) {
  const days = preset === "7d" ? 7 : preset === "30d" ? 30 : 1;
  const end = Math.floor(time / 3600000) * 3600000;
  return { from: new Date(end - days * 86400000).toISOString(), to: new Date(end).toISOString(),
    interval: days === 1 ? "hour" as const : "day" as const };
}

export function isFuture(value: string) {
  return Date.parse(value) > Date.now();
}
