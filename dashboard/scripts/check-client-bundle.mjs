import { readdir, readFile } from "node:fs/promises";

const root = new URL("../.next/static/", import.meta.url);
const files = (await readdir(root, { recursive: true, withFileTypes: true }))
  .filter((entry) => entry.isFile() && /\.(js|map|css)$/.test(entry.name));
if (!files.length) throw new Error("Production client assets are missing.");

const serverMarkers = ["ADMIN_TOKEN", "GATEWAY_URL", "gateway_admin_session", "/auth/admin/login",
  "gateway_customer_session", "BYOK_ENCRYPTION_KEYS", "CUSTOMER_SMTP_PASSWORD"];
const canaries = [process.env.ADMIN_TOKEN, process.env.DASHBOARD_BUNDLE_CANARY, process.env.BYOK_ENCRYPTION_KEYS].filter(Boolean);
for (const file of files) {
  const source = await readFile(`${file.parentPath}/${file.name}`, "utf8");
  if ([...serverMarkers, ...canaries].some((marker) => source.includes(marker))) {
    throw new Error(`Server authentication material found in client asset ${file.name}.`);
  }
}
console.log(`Checked ${files.length} production client assets.`);
