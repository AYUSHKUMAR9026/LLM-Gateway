import "server-only";
import { readFile } from "node:fs/promises";
import { parse } from "yaml";
import { z } from "zod";

const schema = z.object({ models: z.array(z.object({
  name: z.string(), tier: z.string(), enabled: z.boolean().optional(),
  input_price_per_1m: z.coerce.string().optional(),
  output_price_per_1m: z.coerce.string().optional(),
  supports_tools: z.boolean().optional(), supports_json_mode: z.boolean().optional(),
  context_window: z.number().optional(),
})) });

export async function registry() {
  if (!process.env.DASHBOARD_MODELS_PATH) return null;
  try {
    const source = await readFile(process.env.DASHBOARD_MODELS_PATH, "utf8");
    return schema.parse(parse(source, { maxAliasCount: 0 })).models;
  } catch {
    return null;
  }
}
