import next from "eslint-config-next/core-web-vitals";
import nextTypescript from "eslint-config-next/typescript";

const config = [...next, ...nextTypescript, {
  ignores: [".next/**", "src/lib/openapi.ts", "next-env.d.ts", "playwright-report/**", "test-results/**"],
}];

export default config;
