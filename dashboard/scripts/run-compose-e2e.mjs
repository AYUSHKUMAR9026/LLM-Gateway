import { randomBytes } from "node:crypto";
import { spawnSync } from "node:child_process";
import { fileURLToPath } from "node:url";

const cwd = fileURLToPath(new URL("../../", import.meta.url));
const username = `e2e-${randomBytes(5).toString("hex")}`;
const password = randomBytes(30).toString("base64url");
const slug = `demo-${username}`;

function compose(args, input) {
  const result = spawnSync("docker", ["compose", ...args], { cwd, input, encoding: "utf8" });
  if (result.status !== 0) throw new Error(`Compose fixture failed at ${args.slice(0, 3).join(" ")}.`);
  return result.stdout.trim();
}

const cli = ["exec", "-T", "api", "python", "-m", "app.cli"];
compose(["exec", "-T", "api", "alembic", "upgrade", "head"]);
compose([...cli, "create-admin", "--username", username], `${password}\n${password}\n`);
const tenant = JSON.parse(compose([...cli, "demo-data", "--slug", slug]));
if (tenant.seeded_requests < 1) throw new Error("Demo data did not seed any requests.");

const environment = { ...process.env, DASHBOARD_E2E_USERNAME: username, DASHBOARD_E2E_PASSWORD: password };
if (process.env.DASHBOARD_MEASURE === "1") {
  environment.DASHBOARD_FIXTURE_KEY = JSON.parse(compose([...cli, "create-key", "--tenant-id", tenant.tenant_id])).key;
}
const playwright = fileURLToPath(new URL("../node_modules/@playwright/test/cli.js", import.meta.url));
const result = spawnSync(process.execPath, [playwright, "test", ...process.argv.slice(2)], {
  cwd: fileURLToPath(new URL("../", import.meta.url)), env: environment, stdio: "inherit",
});
process.exitCode = result.status ?? 1;
