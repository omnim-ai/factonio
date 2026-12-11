import { describe, expect, spyOn, test } from "bun:test";
import { mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import {
  BASELINE_PATH,
  type Baseline,
  type Hit,
  RULES,
  evaluate,
  formatBaseline,
  isPureLocFile,
  isScanned,
  main,
  parseBaseline,
  pureLoc,
  scanSource,
  scannedFiles,
} from "./desktop-mirror-check";

const rulesOf = (line: string): string[] => scanSource(line, "source.tsx").map(h => h.rule);

const MIRROR_MARKERS = [
  "// Client-side mirror of metrics.aggregate_panel_verdicts over the polled data",
  "// client mirror of `signal=attention`",
  "// a client side mirror of the queue",
  "// the Desktop twin of `trail/countersign.countersign_covers`",
  "// validation mirrors the backend",
  "// Mirrors trail.py `_routine_sql`: these results",
  "// mirroring backend summarize_panel's lanes",
  "// mirrored of the backend rules",
  "// mirrors `vocabulary.has_holdout_reference`",
  "// (Python parity on purpose)",
  "// match the backend's `Fraction(str(x))` exactly",
];

const NOT_MIRROR_MARKERS = [
  "// Mirrors the Hermes Desktop plugin contract (types only).",
  "// mirror the layout of the sidebar",
  "const mirror = true;",
  "// mirrors `x` exactly",
  "// a mirror image",
];

const DISPLAY_GATES = [
  "function f() { return u.state === 'attention' && u.badge === 'Rejected' ? 'reject' : 'open' }",
  `function f() { if (badge !== "Ready") return; }`,
  "if ('Needs you' == label) x()",
  "if (badge != 'Inconclusive') x()",
  "const OPEN_BADGES: ReadonlySet<unknown> = new Set(['Rejected', 'Inconclusive'])",
  "const open = new Set([other, \"Ready\"]);",
  "export const OPEN = new Set( [\"Ready\"] );",
  "export const OPEN = new Set<string>([\"Ready\"]);",
  "const s = new  Set <Badge<string>> (\t[ 'Needs you' ]);",
  "if (OPEN.has('Rejected')) go()",
  "if (list.includes( \"Needs you\")) go()",
  "switch (b) { case 'Ready': x(); }",
  `switch (b) { case "Inconclusive" : x(); }`,
  "export const OPEN = new Set([labels[0], \"Ready\"]);",
  "export const OPEN = new Set([\"]\", \"Ready\"]);",
  "export const OPEN = new Set<string[]>([\"Ready\"]);",
  "const s = new Set([/* ] */ 'Rejected']);",
  "if (b === `Ready`) x()",
  "if ((('Ready')) !== b) x()",
];

const NOT_DISPLAY_GATES = [
  "const LABELS = { ready: 'Ready', rejected: 'Rejected' };",
  "function f() { return { badge: 'Rejected' }; }",
  "const badge = 'Needs you';",
  "if (badge === 'rejected') x()",
  "if (state === 'Done') x()",
  "const f = (b: string) => b ? 'Ready' : 'Inconclusive';",
  "const v = <X label={'Needs you'} />;",
  "const s = new Set<string>(); const t = ['Ready'];",
  "const LABELS = new Map([['ready', 'Ready']]);",
  "const labels = ['Ready'];",
  "const v = <Badge label=\"Ready\">Ready</Badge>;",
  "const s = new Set(labels); const t = ['Ready'];",
  "if (badge === `${'Ready'}`) x()",
  "// if (badge === 'Ready') x()",
  "const msg = \"badge === 'Ready'\";",
  "if (b < 'Ready') x()",
  "x.add('Ready'); has('Ready');",
];

const LINE_TERMINATORS = ["\n", "\r\n", "\r", "\u2028", "\u2029"] as const;
const SEP_GATE_LINE = "if (badge === \"Ready\") act(); // client mirror";

describe("scanSource", () => {
  test("mirror-marker matches announced client-side mirrors, case-insensitively", () => {
    for (const line of MIRROR_MARKERS) expect(rulesOf(line)).toEqual(["mirror-marker"]);
  });
  test("mirror-marker ignores legitimate uses of 'mirror'", () => {
    for (const line of NOT_MIRROR_MARKERS) expect(rulesOf(line)).toEqual([]);
  });
  test("display-string-gate matches badges as operands, has/includes args, Set members and case labels", () => {
    for (const line of DISPLAY_GATES) expect(rulesOf(line)).toEqual(["display-string-gate"]);
  });
  test("display-string-gate ignores display tables, assignments and other literals", () => {
    for (const line of NOT_DISPLAY_GATES) expect(rulesOf(line)).toEqual([]);
  });
  test("display-string-gate finds multi-line gates on the badge literal's line, once per line", () => {
    const text = "const OPEN = new Set([\n  // ] closes nothing\n  \"Ready\", 'Rejected',\n]);\nswitch (b) {\n  case 'Needs you':\n    break;\n}\n";
    expect(scanSource(text).map(h => [h.rule, h.line, h.text])).toEqual([
      ["display-string-gate", 3, "\"Ready\", 'Rejected',"],
      ["display-string-gate", 6, "case 'Needs you':"],
    ]);
  });
  test("display-string-gate attributes wrapped badges to the literal's own line", () => {
    const parens = "const S = new Set([\"Ready\", (\n  \"Rejected\"\n)]);\n";
    expect(scanSource(parens).map(h => [h.line, h.text])).toEqual([[1, "const S = new Set([\"Ready\", ("], [2, "\"Rejected\""]]);
    const cast = "const ok = b === (\n  'Ready' as const\n);\nconst n = x!.has((\n  'Rejected' satisfies string\n)!);\n";
    expect(scanSource(cast).map(h => h.line)).toEqual([2, 5]);
  });
  test("hits use TypeScript's line numbering for every line terminator", () => {
    for (const sep of LINE_TERMINATORS) {
      for (const tail of ["", "\n"]) {
        const text = `const before = 1;${sep}const other = 2;${sep}${SEP_GATE_LINE}${tail}`;
        expect(scanSource(text).map(h => [h.rule, h.line, h.text])).toEqual([
          ["mirror-marker", 3, SEP_GATE_LINE], ["display-string-gate", 3, SEP_GATE_LINE],
        ]);
      }
    }
  });
  test("display-string-gate unwraps as const / parenthesized Set arrays", () => {
    for (const line of [
      "const S = new Set([\"Ready\"] as const);", "const S = new Set(([\"Ready\"]));",
      "const S = new Set([\"Ready\"] satisfies string[]);", "if (u.badge === (\"Ready\" as const)) x()",
    ]) expect(rulesOf(line)).toEqual(["display-string-gate"]);
  });
  test("display-string-gate parses .tsx as JSX and .ts as TypeScript", () => {
    const jsx = "export const V = () => <b>{x === 'Ready' ? 'Ready' : null}</b>;\n";
    expect(scanSource(jsx, "src/desktop/views/V.tsx").map(h => h.line)).toEqual([1]);
    const cast = "const ok = <string>b === 'Ready';\n";
    expect(scanSource(cast, "src/desktop/pure/a.ts").map(h => h.line)).toEqual([1]);
  });
  test("display-string-gate is case-sensitive", () => {
    expect(rulesOf("if (b === 'READY') x()")).toEqual([]);
    expect(rulesOf("if (b === 'needs you') x()")).toEqual([]);
  });
  test("a line counts once per rule, with 1-based line numbers and trimmed text", () => {
    const text = "ok\n  // client mirror; client mirror again\nif (a === 'Ready' || b === 'Rejected') x() // mirrors the backend\n";
    expect(scanSource(text)).toEqual([
      { rule: "mirror-marker", line: 2, text: "// client mirror; client mirror again" },
      { rule: "mirror-marker", line: 3, text: "if (a === 'Ready' || b === 'Rejected') x() // mirrors the backend" },
      { rule: "display-string-gate", line: 3, text: "if (a === 'Ready' || b === 'Rejected') x() // mirrors the backend" },
    ]);
  });
  test("clean text has no hits", () => {
    expect(scanSource("")).toEqual([]);
    expect(scanSource("export const x = 1;\n")).toEqual([]);
  });
  test("fails closed on malformed syntax, naming file and 1-based line", () => {
    expect(() => scanSource("const a = 1;\nif (b === 'Ready') {\n", "src/desktop/pure/a.ts")).toThrow(/^src\/desktop\/pure\/a\.ts:3: Expected `}` but found `EOF`$/);
    expect(() => scanSource("ok();\nlabel={'Needs you'}\n", "src/desktop/views/V.tsx")).toThrow(/^src\/desktop\/views\/V\.tsx:2: /);
  });
  test("non-ASCII text before a badge keeps the right line", () => {
    // UTF-8 byte offsets would push the literal 20+ units further, onto line 3.
    const text = "const é = 'é😀😀😀😀😀😀😀😀😀😀';\nif (b === 'Ready') x()\nok();\n";
    expect(scanSource(text).map(h => [h.rule, h.line, h.text])).toEqual([["display-string-gate", 2, "if (b === 'Ready') x()"]]);
  });
  test("a private #has method is not a membership gate", () => {
    expect(rulesOf("class C { #has(x: string) { return x; } f() { return this.#has('Ready'); } }")).toEqual([]);
    expect(rulesOf("class C { f(s: Set<string>) { return s.has('Ready'); } }")).toEqual(["display-string-gate"]);
  });
});

describe("file selection", () => {
  test("scans src/desktop .ts/.tsx (including .d.ts) but never tests or src/desktop/test/", () => {
    for (const p of ["src/desktop/pure/a.ts", "src/desktop/views/x/B.tsx", "src/desktop/types/sdk.d.ts", "src/desktop/index.tsx"]) {
      expect(isScanned(p)).toBe(true);
    }
    for (const p of [
      "src/desktop/pure/a.test.ts", "src/desktop/views/B.test.tsx", "src/desktop/test/helpers.ts", "src/desktop/test/x/y.tsx",
      "src/desktop/styles/a.css", "tools/desktop/a.ts", "xsrc/desktop/a.ts", "src/desktop/a.js",
    ]) {
      expect(isScanned(p)).toBe(false);
    }
  });
  test("pure LOC counts only non-recursive production src/desktop/pure/*.ts", () => {
    expect(isPureLocFile("src/desktop/pure/a.ts")).toBe(true);
    for (const p of ["src/desktop/pure/a.test.ts", "src/desktop/pure/sub/a.ts", "src/desktop/pure/a.tsx", "src/desktop/api/a.ts"]) {
      expect(isPureLocFile(p)).toBe(false);
    }
  });
});

describe("pureLoc", () => {
  test("equals wc -l plus one for an unterminated last line", () => {
    expect(pureLoc("")).toBe(0);
    expect(pureLoc("\n")).toBe(1);
    expect(pureLoc("a")).toBe(1);
    expect(pureLoc("a\nb")).toBe(2);
    expect(pureLoc("a\nb\n")).toBe(2);
    expect(pureLoc("a\n\n\n")).toBe(3);
  });
});

const BASE: Baseline = {
  schema_version: 1,
  max_pure_loc: 10,
  violations: { "src/desktop/pure/a.ts": { "mirror-marker": 2 }, "src/desktop/pure/b.ts": { "display-string-gate": 1, "mirror-marker": 1 } },
};
const CANONICAL = formatBaseline(BASE);

describe("parseBaseline", () => {
  test("round-trips the canonical form", () => {
    expect(parseBaseline(CANONICAL)).toEqual(BASE);
    expect(CANONICAL.endsWith("}\n")).toBe(true);
    expect(CANONICAL.startsWith('{\n  "max_pure_loc": 10,\n  "schema_version": 1,\n  "violations": {\n')).toBe(true);
  });
  test("accepts any key order and whitespace of a schema-valid baseline", () => {
    for (const raw of [sortedJson(BASE), JSON.stringify(BASE), `${JSON.stringify(BASE, null, 4)}\n`]) expect(parseBaseline(raw)).toEqual(BASE);
  });
  test("the committed baseline is formatted as json.dumps(indent=2, sort_keys=True)", () => {
    const root = join(dirname(import.meta.path), "..", "..");
    const raw = readFileSync(join(root, BASELINE_PATH), "utf8");
    expect(formatBaseline(parseBaseline(raw))).toBe(raw);
    expect(sortedJson(JSON.parse(raw))).toBe(raw);
  });
  const bad = (data: unknown): string => `${JSON.stringify(data, null, 2)}\n`;
  const cases: ReadonlyArray<readonly [string, string, string]> = [
    ["invalid JSON", "{", "not valid JSON"],
    ["empty", "", "not valid JSON"],
    ["array", "[]\n", "JSON object"],
    ["missing key", bad({ schema_version: 1, max_pure_loc: 1 }), "keys must be exactly"],
    ["unknown top-level key", bad({ ...BASE, extra: 1 }), "keys must be exactly"],
    ["schema_version 2", bad({ ...BASE, schema_version: 2 }), "schema_version"],
    ["schema_version string", bad({ ...BASE, schema_version: "1" }), "schema_version"],
    ["max_pure_loc bool", bad({ ...BASE, max_pure_loc: true }), "max_pure_loc"],
    ["max_pure_loc negative", bad({ ...BASE, max_pure_loc: -1 }), "max_pure_loc"],
    ["max_pure_loc float", bad({ ...BASE, max_pure_loc: 1.5 }), "max_pure_loc"],
    ["max_pure_loc string", bad({ ...BASE, max_pure_loc: "10" }), "max_pure_loc"],
    ["violations array", bad({ ...BASE, violations: [] }), "violations must be an object"],
    ["non-desktop key", bad({ ...BASE, violations: { "tools/desktop/a.ts": { "mirror-marker": 1 } } }), "not a scanned"],
    ["test-file key", bad({ ...BASE, violations: { "src/desktop/pure/a.test.ts": { "mirror-marker": 1 } } }), "not a scanned"],
    ["traversal key", bad({ ...BASE, violations: { "src/desktop/../x.ts": { "mirror-marker": 1 } } }), "not a scanned"],
    ["empty entry", bad({ ...BASE, violations: { "src/desktop/pure/a.ts": {} } }), "non-empty object"],
    ["unknown rule", bad({ ...BASE, violations: { "src/desktop/pure/a.ts": { "mirror": 1 } } }), "unknown rule id"],
    ["zero count", bad({ ...BASE, violations: { "src/desktop/pure/a.ts": { "mirror-marker": 0 } } }), "positive integer"],
    ["string count", bad({ ...BASE, violations: { "src/desktop/pure/a.ts": { "mirror-marker": "1" } } }), "positive integer"],
    ["duplicate top-level key", CANONICAL.replace('"max_pure_loc": 10,', '"max_pure_loc": 11,\n  "max_pure_loc": 10,'), 'duplicate key "max_pure_loc"'],
    ["duplicate file key", CANONICAL.replace('"violations": {\n', '"violations": {\n    "src/desktop/pure/b.ts": {"mirror-marker": 9},\n'), 'duplicate key "src/desktop/pure/b.ts"'],
    ["duplicate escaped rule key", CANONICAL.replace('"mirror-marker": 2', '"mirror-marker": 2, "mirror-marke\\u0072": 3'), 'duplicate key "mirror-marker"'],
  ];
  test("fails closed on malformed or non-canonical baselines", () => {
    for (const [, raw, message] of cases) {
      expect(raw).not.toBe(CANONICAL);
      expect(() => parseBaseline(raw)).toThrow(message);
    }
  });
});

/** Python's `json.dumps(data, indent=2, sort_keys=True) + "\n"`, independent of formatBaseline. */
function sortedJson(data: unknown): string {
  const sortKeys = (v: unknown): unknown =>
    v !== null && typeof v === "object" && !Array.isArray(v)
      ? Object.fromEntries(Object.entries(v).sort(([a], [b]) => (a < b ? -1 : 1)).map(([k, x]) => [k, sortKeys(x)]))
      : v;
  return `${JSON.stringify(sortKeys(data), null, 2)}\n`;
}

const hit = (rule: Hit["rule"], line: number): Hit => ({ rule, line, text: `line ${line}` });
const LIVE_OK: ReadonlyMap<string, readonly Hit[]> = new Map([
  ["src/desktop/pure/a.ts", [hit("mirror-marker", 3), hit("mirror-marker", 9)]],
  ["src/desktop/pure/b.ts", [hit("display-string-gate", 1), hit("mirror-marker", 2)]],
  ["src/desktop/views/C.tsx", []],
]);
const kinds = (live: ReadonlyMap<string, readonly Hit[]>, loc: number, baseline: Baseline = BASE): string[] =>
  evaluate(live, loc, baseline).map(f => `${f.kind}: ${f.detail}`);

describe("evaluate", () => {
  test("passes when live hits and pure LOC match the baseline exactly", () => {
    expect(evaluate(LIVE_OK, 10, BASE)).toEqual([]);
  });
  test("(a) over-baseline hits fail and name every matching line", () => {
    const live = new Map(LIVE_OK).set("src/desktop/pure/a.ts", [hit("mirror-marker", 3), hit("mirror-marker", 9), hit("mirror-marker", 12)]);
    expect(kinds(live, 10)).toEqual([
      "mirror-marker: src/desktop/pure/a.ts:3 line 3 (3 hits > baseline 2)",
      "mirror-marker: src/desktop/pure/a.ts:9 line 9 (3 hits > baseline 2)",
      "mirror-marker: src/desktop/pure/a.ts:12 line 12 (3 hits > baseline 2)",
    ]);
  });
  test("(a) unlisted hits fail, in a listed file under another rule and in an unlisted file", () => {
    const live = new Map(LIVE_OK)
      .set("src/desktop/pure/a.ts", [hit("mirror-marker", 3), hit("mirror-marker", 9), hit("display-string-gate", 4)])
      .set("src/desktop/views/C.tsx", [hit("display-string-gate", 7)]);
    expect(kinds(live, 10)).toEqual([
      "display-string-gate: src/desktop/pure/a.ts:4 line 4 (not in baseline)",
      "display-string-gate: src/desktop/views/C.tsx:7 line 7 (not in baseline)",
    ]);
  });
  test("(b) a baseline entry above the live count is stale", () => {
    const live = new Map(LIVE_OK).set("src/desktop/pure/a.ts", [hit("mirror-marker", 3)]);
    expect(kinds(live, 10)).toEqual(["stale-baseline: src/desktop/pure/a.ts mirror-marker: baseline 2 > live 1; shrink the entry"]);
    const none = new Map(LIVE_OK).set("src/desktop/pure/a.ts", []);
    expect(kinds(none, 10)).toEqual(["stale-baseline: src/desktop/pure/a.ts mirror-marker: baseline 2 > live 0; shrink the entry"]);
  });
  test("(b) a baseline entry for a missing or unscanned file is stale", () => {
    const live = new Map(LIVE_OK);
    live.delete("src/desktop/pure/b.ts");
    expect(kinds(live, 10)).toEqual(["stale-baseline: src/desktop/pure/b.ts: not a scanned file; remove the entry"]);
  });
  test("(b) a zero count is stale even if it bypassed parsing", () => {
    const zero: Baseline = { ...BASE, violations: { ...BASE.violations, "src/desktop/views/C.tsx": { "mirror-marker": 0 } } };
    expect(kinds(LIVE_OK, 10, zero)).toEqual(["stale-baseline: src/desktop/views/C.tsx mirror-marker: count 0 must be positive; remove it"]);
  });
  test("(c) pure LOC growth and a stale (too generous) max_pure_loc both fail", () => {
    expect(kinds(LIVE_OK, 11)).toEqual(["pure-loc-budget: live 11 > max 10"]);
    expect(kinds(LIVE_OK, 9)).toEqual(["pure-loc-budget: stale max_pure_loc: live 9 < max 10; lower the baseline"]);
  });
  test("rule ids are pinned", () => {
    expect([...RULES]).toEqual(["display-string-gate", "mirror-marker"]);
  });
});

describe("main (temp fixture trees)", () => {
  const write = (root: string, rel: string, text: string): void => {
    mkdirSync(dirname(join(root, rel)), { recursive: true });
    writeFileSync(join(root, rel), text);
  };
  const fixture = (body: (root: string) => void): void => {
    const root = mkdtempSync(join(tmpdir(), "desktop-mirror-check-"));
    try {
      write(root, "src/desktop/pure/a.ts", "// client-side mirror of x.py\nexport const a = 1;\n");
      write(root, "src/desktop/pure/a.test.ts", "// client mirror\nif (b === 'Ready') x()\n");
      write(root, "src/desktop/test/helpers.ts", "// client mirror\n");
      write(root, "src/desktop/views/V.tsx", "export const V = () => null;\n");
      write(root, BASELINE_PATH, formatBaseline({ schema_version: 1, max_pure_loc: 2, violations: { "src/desktop/pure/a.ts": { "mirror-marker": 1 } } }));
      body(root);
    } finally {
      rmSync(root, { recursive: true, force: true });
    }
  };
  const run = (root: string): { code: number; out: string; err: string } => {
    const log = spyOn(console, "log").mockImplementation(() => undefined);
    const error = spyOn(console, "error").mockImplementation(() => undefined);
    try {
      const code = main(root);
      return { code, out: log.mock.calls.flat().join("\n"), err: error.mock.calls.flat().join("\n") };
    } finally {
      log.mockRestore();
      error.mockRestore();
    }
  };
  test("passes on a matching tree and never scans tests", () => {
    fixture(root => {
      expect(scannedFiles(root)).toEqual(["src/desktop/pure/a.ts", "src/desktop/views/V.tsx"]);
      expect(run(root)).toEqual({ code: 0, out: "desktop-mirror-check: 2 files checked, no violations", err: "" });
    });
  });
  test("an injected display-string gate fails naming file and rule", () => {
    fixture(root => {
      write(root, "src/desktop/views/V.tsx", "export const V = (b: string) => b === 'Needs you';\n");
      const r = run(root);
      expect(r.code).toBe(1);
      expect(r.err).toBe("  error display-string-gate: src/desktop/views/V.tsx:1 export const V = (b: string) => b === 'Needs you'; (not in baseline)");
      expect(r.out).toBe("desktop-mirror-check: 2 files checked, 1 failure(s)");
    });
  });
  test("same-line Set badge literals with whitespace or type arguments fail; display tables pass", () => {
    for (const line of [
      "export const OPEN = new Set( [\"Ready\"] );", "export const OPEN = new Set<string>([\"Ready\"]);",
      "export const OPEN = new Set([labels[0], \"Ready\"]);", "export const OPEN = new Set([\"]\", \"Ready\"]);",
    ]) {
      fixture(root => {
        write(root, "src/desktop/views/Eligibility.ts", `${line}\n`);
        const r = run(root);
        expect(r.code).toBe(1);
        expect(r.err).toBe(`  error display-string-gate: src/desktop/views/Eligibility.ts:1 ${line} (not in baseline)`);
      });
    }
    fixture(root => {
      write(root, "src/desktop/views/Eligibility.ts", "export const LABELS = { ready: 'Ready' };\nexport const S = new Set<string>();\n");
      expect(run(root).code).toBe(0);
    });
  });
  test("a multi-line Set badge fails on the literal's line", () => {
    fixture(root => {
      write(root, "src/desktop/views/Eligibility.ts", "export const OPEN = new Set([\n  \"Ready\",\n]);\n");
      const r = run(root);
      expect(r.code).toBe(1);
      expect(r.err).toBe("  error display-string-gate: src/desktop/views/Eligibility.ts:2 \"Ready\", (not in baseline)");
    });
  });
  test("a parenthesized multi-line Set badge adds a literal line that exceeds a 1-hit baseline", () => {
    fixture(root => {
      const baseline = { "src/desktop/pure/a.ts": { "mirror-marker": 1 }, "src/desktop/views/Eligibility.ts": { "display-string-gate": 1 } } as const;
      write(root, BASELINE_PATH, formatBaseline({ schema_version: 1, max_pure_loc: 2, violations: baseline }));
      write(root, "src/desktop/views/Eligibility.ts", "export const OPEN = new Set([\"Ready\"]);\n");
      expect(run(root).code).toBe(0);
      write(root, "src/desktop/views/Eligibility.ts", "export const OPEN = new Set([\"Ready\", (\n  \"Rejected\"\n)]);\n");
      const r = run(root);
      expect(r.code).toBe(1);
      expect(r.err).toBe([
        "  error display-string-gate: src/desktop/views/Eligibility.ts:1 export const OPEN = new Set([\"Ready\", ( (2 hits > baseline 1)",
        "  error display-string-gate: src/desktop/views/Eligibility.ts:2 \"Rejected\" (2 hits > baseline 1)",
      ].join("\n"));
    });
  });
  test("a badge after CR, CRLF, LF, U+2028 or U+2029 line breaks fails on line 3", () => {
    for (const sep of LINE_TERMINATORS) {
      for (const tail of ["", "\n"]) {
        fixture(root => {
          write(root, "src/desktop/views/Eligibility.ts", `const before = 1;${sep}const other = 2;${sep}${SEP_GATE_LINE}${tail}`);
          const r = run(root);
          expect(r.code).toBe(1);
          expect(r.err.split("\n").sort()).toEqual([
            `  error display-string-gate: src/desktop/views/Eligibility.ts:3 ${SEP_GATE_LINE} (not in baseline)`,
            `  error mirror-marker: src/desktop/views/Eligibility.ts:3 ${SEP_GATE_LINE} (not in baseline)`,
          ]);
        });
      }
    }
  });
  test("a sort_keys=True JSON baseline edit reports the exact stale entry or budget", () => {
    const base = { schema_version: 1, max_pure_loc: 2, violations: { "src/desktop/pure/a.ts": { "mirror-marker": 1 } } };
    const edits: ReadonlyArray<readonly [object, string]> = [
      [{ ...base, violations: { "src/desktop/pure/a.ts": { "mirror-marker": 2 } } }, "  error stale-baseline: src/desktop/pure/a.ts mirror-marker: baseline 2 > live 1; shrink the entry"],
      [{ ...base, violations: { ...base.violations, "src/desktop/pure/gone.ts": { "mirror-marker": 1 } } }, "  error stale-baseline: src/desktop/pure/gone.ts: not a scanned file; remove the entry"],
      [{ ...base, max_pure_loc: 3 }, "  error pure-loc-budget: stale max_pure_loc: live 2 < max 3; lower the baseline"],
    ];
    for (const [edited, diagnostic] of edits) {
      for (const raw of [sortedJson(edited), `${JSON.stringify(edited, null, 2)}\n`]) {
        fixture(root => {
          write(root, BASELINE_PATH, raw);
          const r = run(root);
          expect(r.code).toBe(1);
          expect(r.err).toBe(diagnostic);
        });
      }
    }
  });
  test("pure LOC growth fails", () => {
    fixture(root => {
      write(root, "src/desktop/pure/b.ts", "export const b = 2;\n");
      const r = run(root);
      expect(r.code).toBe(1);
      expect(r.err).toBe("  error pure-loc-budget: live 3 > max 2");
    });
  });
  test("a missing or malformed baseline fails closed", () => {
    fixture(root => {
      rmSync(join(root, BASELINE_PATH));
      const missing = run(root);
      expect(missing.code).toBe(1);
      expect(missing.err).toContain(`error baseline: ${BASELINE_PATH}: ENOENT`);
      write(root, BASELINE_PATH, "{}\n");
      const malformed = run(root);
      expect(malformed.code).toBe(1);
      expect(malformed.err).toContain(`error baseline: ${BASELINE_PATH}: baseline keys must be exactly`);
    });
  });
  test("a malformed source fails closed with an error scan line naming it", () => {
    fixture(root => {
      write(root, "src/desktop/views/V.tsx", "export const V = 1;\nif (b === 'Ready') {\n");
      const r = run(root);
      expect(r.code).toBe(1);
      expect(r.err).toBe("  error scan: src/desktop/views/V.tsx:3: Expected `}` but found `EOF`");
      expect(r.out).toBe("desktop-mirror-check: 0 files checked, 1 failure(s)");
    });
  });
  test("no scanned sources, or no src/desktop at all, fails", () => {
    const root = mkdtempSync(join(tmpdir(), "desktop-mirror-check-empty-"));
    try {
      expect(run(root).code).toBe(1);
      write(root, "src/desktop/pure/a.test.ts", "export {};\n");
      const r = run(root);
      expect(r.code).toBe(1);
      expect(r.err).toBe("  error scan: no src/desktop/ sources found");
    } finally {
      rmSync(root, { recursive: true, force: true });
    }
  });
});
