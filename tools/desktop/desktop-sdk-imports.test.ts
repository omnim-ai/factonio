import { describe, expect, spyOn, test } from "bun:test";
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { main, sdkViolations, sourceFiles } from "./desktop-sdk-imports";

const RUNTIME = [
  `import { host } from "@hermes/plugin-sdk";`,
  `import { type PluginContext, host } from "@hermes/plugin-sdk";`,
  `import sdk from "@hermes/plugin-sdk";`,
  `import sdk, { type PluginContext } from "@hermes/plugin-sdk";`,
  `import * as sdk from "@hermes/plugin-sdk";`,
  `import "@hermes/plugin-sdk";`,
  `import {} from "@hermes/plugin-sdk";`,
  `export { host } from "@hermes/plugin-sdk";`,
  `export { type PluginContext, host } from "@hermes/plugin-sdk";`,
  `export * from "@hermes/plugin-sdk";`,
  `export * as sdk from "@hermes/plugin-sdk";`,
  `export {} from "@hermes/plugin-sdk";`,
  `import sdk = require("@hermes/plugin-sdk");`,
  `export const load = () => import("@hermes/plugin-sdk");`,
  "export const load = () => import(`@hermes/plugin-sdk`);",
  `export const sdk = require("@hermes/plugin-sdk");`,
];

const TYPE_ONLY = [
  `import type { PluginContext } from "@hermes/plugin-sdk";`,
  `import { type PluginContext } from "@hermes/plugin-sdk";`,
  `import { type PluginContext, type HostApi } from "@hermes/plugin-sdk";`,
  `import type * as sdk from "@hermes/plugin-sdk";`,
  `export type { PluginContext } from "@hermes/plugin-sdk";`,
  `export { type PluginContext } from "@hermes/plugin-sdk";`,
  `import type sdk = require("@hermes/plugin-sdk");`,
  `export type Ctx = import("@hermes/plugin-sdk").PluginContext;`,
];

const UNRELATED = [
  `import { useState } from "react";`,
  `import { host } from "@hermes/plugin-sdk-extra";`,
  `export const name = "@hermes/plugin-sdk";`,
  `export const load = (m: string) => import(m);`,
];

const rules = (file: string, text: string) => sdkViolations(file, text).map(v => v.rule);

describe("sdkViolations", () => {
  test.each(RUNTIME)("rejects runtime SDK use outside api/: %s", code => {
    for (const file of ["src/desktop/components/Leak.ts", "src/desktop/views/x/Leak.tsx", "src/desktop/index.tsx"]) {
      expect(rules(file, code)).toEqual(["sdk-runtime-only-in-api"]);
    }
  });

  test.each(TYPE_ONLY)("allows type-only SDK use outside pure/: %s", code => {
    for (const file of ["src/desktop/api/host.ts", "src/desktop/components/TypeOnly.ts", "src/desktop/index.tsx"]) {
      expect(rules(file, code)).toEqual([]);
    }
  });

  test.each(RUNTIME)("allows runtime SDK use in api/: %s", code => {
    expect(rules("src/desktop/api/runtime.ts", code)).toEqual([]);
  });

  test.each([...RUNTIME, ...TYPE_ONLY])("rejects every SDK reference in pure/: %s", code => {
    expect(rules("src/desktop/pure/Leak.ts", code)).toEqual(["sdk-free-pure-core"]);
  });

  test("pure/ tests fall under the runtime rule only", () => {
    expect(rules("src/desktop/pure/x.test.ts", TYPE_ONLY[0] ?? "")).toEqual([]);
    expect(rules("src/desktop/pure/x.test.ts", RUNTIME[0] ?? "")).toEqual(["sdk-runtime-only-in-api"]);
  });

  test.each(UNRELATED)("ignores non-SDK modules and strings: %s", code => {
    expect(rules("src/desktop/pure/cards.ts", code)).toEqual([]);
    expect(rules("src/desktop/components/Banner.tsx", code)).toEqual([]);
  });

  test("reports file, 1-based line and source text", () => {
    const text = `export const a = 1;\n\nimport { host } from "@hermes/plugin-sdk";\n`;
    expect(sdkViolations("src/desktop/components/Leak.ts", text)).toEqual([
      { file: "src/desktop/components/Leak.ts", line: 3, rule: "sdk-runtime-only-in-api", text: `import { host } from "@hermes/plugin-sdk";` },
    ]);
  });

  test.each([
    [`type X = typeof import("@hermes/plugin-sdk");`, `typeof import("@hermes/plugin-sdk")`],
    [`type X = typeof\n  import("@hermes/plugin-sdk").host<string>;`, "typeof"],
    [`export import x = require("@hermes/plugin-sdk");`, `export import x = require("@hermes/plugin-sdk");`],
    [`export\n import x = require("@hermes/plugin-sdk");`, "export"],
    [`export import type x = require("@hermes/plugin-sdk");`, `export import type x = require("@hermes/plugin-sdk");`],
    [`export\nimport type x = require("@hermes/plugin-sdk");`, "export"],
  ])("reports one hit spanning the typeof/export prefix like TypeScript: %s", (code, text) => {
    expect(sdkViolations("src/desktop/pure/Leak.ts", code)).toEqual([{ file: "src/desktop/pure/Leak.ts", line: 1, rule: "sdk-free-pure-core", text }]);
  });

  test("an exported runtime import-equals keeps its export prefix outside api/", () => {
    expect(sdkViolations("src/desktop/components/Forms.ts", `export import sdk = require("@hermes/plugin-sdk");\n`)).toEqual([
      { file: "src/desktop/components/Forms.ts", line: 1, rule: "sdk-runtime-only-in-api", text: `export import sdk = require("@hermes/plugin-sdk");` },
    ]);
    expect(sdkViolations("src/desktop/components/Forms.ts", `// lead\nexport\n import sdk = require("@hermes/plugin-sdk");\n`)).toEqual([
      { file: "src/desktop/components/Forms.ts", line: 2, rule: "sdk-runtime-only-in-api", text: "export" },
    ]);
    expect(sdkViolations("src/desktop/components/Forms.ts", `export import type sdk = require("@hermes/plugin-sdk");\n`)).toEqual([]);
  });

  test("finds nested dynamic imports and parses TSX", () => {
    const text = `export const C = () => <div onClick={() => void import("@hermes/plugin-sdk")} />;\n`;
    expect(rules("src/desktop/views/x/C.tsx", text)).toEqual(["sdk-runtime-only-in-api"]);
  });

  test("enforces deterministic seeded fc.assert and bans Math.random in pure/ tests", () => {
    expect(rules("src/desktop/pure/x.test.ts", "const FC = { seed: 42, numRuns: 50 } as const;\nfc.assert(p, FC);\n")).toEqual([]);
    expect(rules("src/desktop/pure/x.test.ts", "fc.assert(p);\n")).toEqual(["pure-test-seeded-fc"]);
    expect(rules("src/desktop/pure/x.test.ts", "fc.assert(p, { numRuns: 50 });\n")).toEqual(["pure-test-seeded-fc"]);
    expect(rules("src/desktop/pure/x.test.ts", "const FC = { seed: 42 };\nfc.assert(p, FC);\nfc.assert(q, { numRuns: 50 });\n")).toEqual(["pure-test-seeded-fc"]);
    expect(rules("src/desktop/pure/x.test.ts", "const n = Math.random();\n")).toEqual(["pure-test-no-math-random"]);
    // Non-pure tests are outside this rule.
    expect(rules("src/desktop/test/x.test.tsx", "const n = Math.random();\n")).toEqual([]);
  });

  test("rejects canonical ?? retired-alias fallbacks in production src/desktop/", () => {
    expect(rules("src/desktop/pure/x.ts", "export const m = (o: any) => o.max_retries ?? o.max_fix_rounds;\n")).toEqual(["no-legacy-nullish-fallback"]);
    expect(rules("src/desktop/views/x.tsx", "export const w = (o: any) => o.workstream ?? o.tenant;\n")).toEqual(["no-legacy-nullish-fallback"]);
    expect(rules("src/desktop/pure/x.ts", "export const m = (o: any) => Object.hasOwn(o, 'max_retries') ? o.max_retries : o.max_fix_rounds;\n")).toEqual([]);
    expect(rules("src/desktop/pure/x.ts", "export const m = (o: any) => o?.max_retries ?? o?.max_fix_rounds;\n")).toEqual(["no-legacy-nullish-fallback"]);
  });

  test("fails closed on malformed input, naming file and 1-based line", () => {
    expect(() => sdkViolations("src/desktop/components/Bad.ts", "export const a = 1;\nif (a) {\n")).toThrow(/^src\/desktop\/components\/Bad\.ts:3: Expected `}` but found `EOF`$/);
    expect(() => sdkViolations("src/desktop/views/Bad.tsx", "ok();\nlabel={'Needs you'}\n")).toThrow(/^src\/desktop\/views\/Bad\.tsx:2: /);
  });

  test("non-ASCII text before a leak keeps the right line and text", () => {
    // UTF-8 byte offsets would push the import 20+ units further, onto line 3.
    const text = "export const é = 'é😀😀😀😀😀😀😀😀😀😀';\nimport('@hermes/plugin-sdk');\nok();\n";
    expect(sdkViolations("src/desktop/components/Leak.ts", text)).toEqual([
      { file: "src/desktop/components/Leak.ts", line: 2, rule: "sdk-runtime-only-in-api", text: "import('@hermes/plugin-sdk')" },
    ]);
  });

  test("uses TypeScript line numbering for CRLF, CR, U+2028 and U+2029", () => {
    for (const sep of ["\r\n", "\r", "\u2028", "\u2029"]) {
      const text = `export const a = 1;${sep}${sep}import { host } from "@hermes/plugin-sdk";${sep}`;
      expect(sdkViolations("src/desktop/components/Leak.ts", text).map(v => [v.line, v.rule])).toEqual([[3, "sdk-runtime-only-in-api"]]);
    }
  });
});

function fixture(files: Record<string, string>): string {
  const root = mkdtempSync(join(tmpdir(), "factonio-sdk-imports-"));
  for (const [rel, text] of Object.entries(files)) {
    mkdirSync(join(root, rel, ".."), { recursive: true });
    writeFileSync(join(root, rel), text);
  }
  return root;
}

describe("main", () => {
  test("scans nested .ts / .tsx sources but skips .d.ts", () => {
    const root = fixture({
      "src/desktop/types/sdk.d.ts": `declare module "@hermes/plugin-sdk" { export const host: unknown; }\n`,
      "src/desktop/views/a/B.tsx": "export const b = 1;\n",
      "src/desktop/api/host.ts": "export const h = 1;\n",
    });
    try {
      expect(sourceFiles(root, "src/desktop")).toEqual(["src/desktop/api/host.ts", "src/desktop/views/a/B.tsx"]);
      expect(main(root)).toBe(0);
    } finally {
      rmSync(root, { recursive: true, force: true });
    }
  });

  test("reports a malformed source as parse-error and exits 1", () => {
    const root = fixture({ "src/desktop/components/Bad.ts": "export const a = 1;\nif (a) {\n", "src/desktop/api/host.ts": "export const h = 1;\n" });
    const log = spyOn(console, "log").mockImplementation(() => undefined);
    const error = spyOn(console, "error").mockImplementation(() => undefined);
    try {
      expect(main(root)).toBe(1);
      expect(error.mock.calls.flat()).toEqual(["  error parse-error: src/desktop/components/Bad.ts:3 Expected `}` but found `EOF`"]);
      expect(log.mock.calls.flat()).toEqual(["desktop-sdk-imports: 2 files checked, 1 violation(s)"]);
    } finally {
      log.mockRestore();
      error.mockRestore();
      rmSync(root, { recursive: true, force: true });
    }
  });

  test("fails on a violation and on an empty tree", () => {
    const leak = fixture({ "src/desktop/components/Leak.ts": `import { host } from "@hermes/plugin-sdk";\n` });
    const empty = fixture({ "src/desktop/types/sdk.d.ts": "export {};\n" });
    try {
      expect(main(leak)).toBe(1);
      expect(main(empty)).toBe(1);
    } finally {
      rmSync(leak, { recursive: true, force: true });
      rmSync(empty, { recursive: true, force: true });
    }
  });
});
