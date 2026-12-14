import { randomBytes } from "node:crypto";
import { spawnSync } from "node:child_process";
import { fileURLToPath } from "node:url";
import { setTimeout } from "node:timers/promises";

const cwd = fileURLToPath(new URL("../../", import.meta.url));
const username = `e2e-${randomBytes(5).toString("hex")}`;
const password = randomBytes(30).toString("base64url");
const slug = `demo-${username}`;
const api = process.env.DASHBOARD_E2E_API ?? "http://localhost:8000";

function compose(args, input) {
  const result = spawnSync("docker", ["compose", ...args], { cwd, input, encoding: "utf8" });
  if (result.status !== 0) throw new Error(`Compose fixture failed at ${args.slice(0, 3).join(" ")}.`);
  return result.stdout.trim();
}

const cli = ["exec", "-T", "api", "python", "-m", "app.cli"];
compose(["exec", "-T", "api", "alembic", "upgrade", "head"]);
compose([...cli, "create-admin", "--username", username], `${password}\n${password}\n`);
const tenant = JSON.parse(compose([...cli, "create-tenant", "--name", "Demo gateway traffic", "--slug", slug]));
const key = JSON.parse(compose([...cli, "create-key", "--tenant-id", tenant.id])).key;

if (!/^[a-f0-9-]{36}$/.test(tenant.id)) throw new Error("Unexpected fixture tenant identifier.");
for (let index = 0; index < 12; index++) {
  const response = await fetch(`${api}/v1/chat/completions`, {
    method: "POST",
    headers: { Authorization: `Bearer ${key}`, "Content-Type": "application/json" },
    body: JSON.stringify({ model: "mock-echo", messages: [{ role: "user", content: `dashboard fixture payload ${index}` }] }),
  });
  if (!response.ok) throw new Error(`Mock request fixture returned HTTP ${response.status}.`);
  await response.arrayBuffer();
}

const project = ["exec", "-T", "postgres", "psql", "-qAt", "-v", "ON_ERROR_STOP=1",
  "-U", process.env.POSTGRES_USER ?? "gateway", "-d", process.env.POSTGRES_DB ?? "gateway"];
const predicate = `tenant_id = '${tenant.id}'`;
let count = 0;
for (let attempt = 0; attempt < 30 && count < 12; attempt++) {
  count = Number(compose(project, `SELECT count(*) FROM request_logs WHERE ${predicate};`));
  if (count < 12) await setTimeout(1000);
}
if (count < 12) throw new Error("Fixture requests did not reach the usage database.");
compose(project, `WITH fixture AS (
  SELECT id, row_number() OVER (ORDER BY created_at) AS slot FROM request_logs WHERE ${predicate}
) UPDATE request_logs AS logs
  SET created_at = date_trunc('hour', now()) - fixture.slot * interval '1 hour'
  FROM fixture WHERE fixture.id = logs.id;`);
compose([...cli, "rollup"]);

const environment = { ...process.env, DASHBOARD_E2E_USERNAME: username, DASHBOARD_E2E_PASSWORD: password, DASHBOARD_FIXTURE_KEY: key };
const playwright = fileURLToPath(new URL("../node_modules/@playwright/test/cli.js", import.meta.url));
const result = spawnSync(process.execPath, [playwright, "test", ...process.argv.slice(2)], {
  cwd: fileURLToPath(new URL("../", import.meta.url)), env: environment, stdio: "inherit",
});
process.exitCode = result.status ?? 1;
