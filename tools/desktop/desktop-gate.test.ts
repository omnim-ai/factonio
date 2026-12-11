import { describe, expect, test } from "bun:test";
import fc from "fast-check";
import { chmodSync, existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import {
  ALL_MUTATE_SPECS,
  type LineRange,
  MIN_KILL_RATE,
  type MutationSummary,
  GATES,
  changedPureTargets,
  copyInputs,
  exactRelocations,
  formatMutateTargets,
  main,
  mergeLineRanges,
  mutationPassed,
  parseHunkRanges,
  parseMutationArgs,
  parseNameStatusZ,
  pureTargets,
  scoreReport,
  validateBaseRef,
} from "./desktop-gate";

// Deterministic: every property runs with a fixed seed.
const FC = { seed: 4242, numRuns: 200 } as const;

const summary = (killed: number, total: number): MutationSummary => ({
  files: [],
  killed,
  total,
  kill_rate: total === 0 ? 100 : (100 * killed) / total,
});

describe("constants", () => {
  test("full-mode specs and the kill-rate floor are pinned", () => {
    expect(MIN_KILL_RATE).toBe(80);
    expect([...ALL_MUTATE_SPECS]).toEqual(["src/desktop/pure/*.ts", "!src/desktop/pure/*.test.ts"]);
  });
});

describe("GATES.arch", () => {
  test("the No-Mirror check runs last, after depcruise and the SDK import check", () => {
    const arch = GATES["arch"];
    expect(arch?.commands.map(c => [c.bin, ...c.args].join(" "))).toEqual([
      "depcruise --config .dependency-cruiser.cjs src/desktop",
      "bun tools/desktop/desktop-sdk-imports.ts",
      "bun tools/desktop/desktop-mirror-check.ts",
    ]);
    expect(arch?.inputs).toContain("tools/desktop/desktop-mirror-check.ts");
    // Both AST checks import the shared parser helper; the staged tracked-only arch run copies only listed inputs.
    expect(arch?.inputs).toContain("tools/desktop/oxc-ast.ts");
    expect(arch?.inputs).not.toContain(".factonio/frontend_mirror_baseline.json");
    expect(arch?.optionalInputs).toEqual([".factonio/frontend_mirror_baseline.json"]);
  });
});

describe("GATES.test", () => {
  test("stages the committed baseline as a required input for the canonical-baseline test", () => {
    expect(GATES["test"]?.inputs).toContain(".factonio/frontend_mirror_baseline.json");
    expect(GATES["test"]?.optionalInputs).toBeUndefined();
  });
});

describe("GATES.structure", () => {
  test("lints only production src/desktop/ code with the structure config and writes SARIF under build/", () => {
    const structure = GATES["structure"];
    expect(structure?.commands.map(c => [c.bin, ...c.args].join(" "))).toEqual([
      "oxlint -c .factonio/oxlint-structure.json --deny-warnings --ignore-pattern src/desktop/test/** "
        + "--ignore-pattern **/*.test.ts --ignore-pattern **/*.test.tsx --format sarif src/desktop",
    ]);
    expect(structure?.commands.map(c => c.sarif)).toEqual(["build/factonio/structure-js.sarif"]);
    expect(structure?.inputs).toEqual([".factonio/oxlint-structure.json", "src/desktop"]);
    expect(structure?.stage).toBeUndefined();
  });

  test("no other gate redirects its output to a report file", () => {
    const redirected = Object.entries(GATES).filter(([, g]) => g.commands.some(c => c.sarif !== undefined));
    expect(redirected.map(([name]) => name)).toEqual(["structure"]);
  });
});

describe("copyInputs", () => {
  const withDirs = (body: (root: string, stage: string) => void): void => {
    const root = mkdtempSync(join(tmpdir(), "desktop-gate-copy-root-"));
    const stage = mkdtempSync(join(tmpdir(), "desktop-gate-copy-stage-"));
    try {
      mkdirSync(join(root, "src", "desktop"), { recursive: true });
      writeFileSync(join(root, "src", "desktop", "a.ts"), "a\n");
      writeFileSync(join(root, "package.json"), "{}\n");
      body(root, stage);
    } finally {
      rmSync(root, { recursive: true, force: true });
      rmSync(stage, { recursive: true, force: true });
    }
  };
  test("copies required inputs and an optional input that exists", () => {
    withDirs((root, stage) => {
      mkdirSync(join(root, ".factonio"));
      writeFileSync(join(root, ".factonio", "b.json"), "{\"b\": 1}\n");
      copyInputs(root, stage, ["package.json", "src/desktop"], [".factonio/b.json"]);
      expect(readFileSync(join(stage, "src", "desktop", "a.ts"), "utf8")).toBe("a\n");
      expect(readFileSync(join(stage, "package.json"), "utf8")).toBe("{}\n");
      expect(readFileSync(join(stage, ".factonio", "b.json"), "utf8")).toBe("{\"b\": 1}\n");
    });
  });
  test("a missing optional input is skipped without throwing", () => {
    withDirs((root, stage) => {
      copyInputs(root, stage, ["package.json"], [".factonio/b.json"]);
      expect(existsSync(join(stage, "package.json"))).toBe(true);
      expect(existsSync(join(stage, ".factonio"))).toBe(false);
    });
  });
  test("a missing required input throws before anything is copied", () => {
    withDirs((root, stage) => {
      expect(() => copyInputs(root, stage, ["package.json", "nope.json"])).toThrow("missing gate input: nope.json");
      expect(existsSync(join(stage, "package.json"))).toBe(false);
    });
  });
});

describe("pureTargets", () => {
  test("keeps only production src/desktop/pure/*.ts files, sorted and unique", () => {
    expect(
      pureTargets([
        "src/desktop/pure/b.ts",
        "src/desktop/pure/a.ts",
        "src/desktop/pure/b.ts",
        "src/desktop/pure/a.test.ts",
        "src/desktop/pure/sub/c.ts",
        "src/desktop/api/x.ts",
        "src/desktop/pure/d.tsx",
        "xsrc/desktop/pure/e.ts",
        "",
      ]),
    ).toEqual(["src/desktop/pure/a.ts", "src/desktop/pure/b.ts"]);
  });
});

describe("validateBaseRef", () => {
  test("accepts ordinary refs unchanged", () => {
    for (const ref of ["HEAD", "origin/main", "main~2", "abc123", "refs/heads/x"]) expect(validateBaseRef(ref)).toBe(ref);
  });
  test("rejects empty, option-like and untrimmed refs", () => {
    for (const ref of ["", " ", "\t", " HEAD", "HEAD ", "HEAD\n", "-x", "--all", "--output=/tmp/x"]) {
      expect(() => validateBaseRef(ref)).toThrow();
    }
  });
});

describe("exactRelocations", () => {
  const LEGACY = "desktop-src/pure/cards.ts";
  test("keeps exact same-basename relocations from desktop-src/pure/ into src/desktop/pure/, sorted and unique", () => {
    const raw = ["R100", "desktop-src/pure/b.ts", "src/desktop/pure/b.ts", "R100", LEGACY, CARDS, "R100", LEGACY, CARDS, ""].join("\0");
    expect(exactRelocations(raw)).toEqual(["src/desktop/pure/b.ts", CARDS]);
  });
  test("ignores partial, renamed, cross-layer, nested, test and out-of-tree relocations", () => {
    for (const [status, from, to] of [
      ["R099", LEGACY, CARDS],
      ["R100", LEGACY, "src/desktop/pure/other.ts"],
      ["R100", "src/desktop/pure/old.ts", CARDS],
      ["R100", "desktop-src/api/cards.ts", CARDS],
      ["R100", "xdesktop-src/pure/cards.ts", CARDS],
      ["R100", "desktop-src/pure/sub/a.ts", "src/desktop/pure/sub/a.ts"],
      ["R100", "desktop-src/pure/a.test.ts", "src/desktop/pure/a.test.ts"],
      ["R100", "desktop-src/pure/a.tsx", "src/desktop/pure/a.tsx"],
      ["R100", "desktop-src/api/a.ts", "src/desktop/api/a.ts"],
      ["R100", "desktop-src/pure/a.ts", "x/src/desktop/pure/a.ts"],
    ] as const) {
      expect(exactRelocations([status, from, to, ""].join("\0"))).toEqual([]);
    }
  });
  test("empty output has no relocations", () => {
    expect(exactRelocations("")).toEqual([]);
    expect(exactRelocations("\0")).toEqual([]);
  });
  test("non-rename statuses and truncated entries fail closed", () => {
    for (const raw of ["M\0src/desktop/pure/a.ts\0", "A\0src/desktop/pure/a.ts\0", "C100\0a\0b\0", "R\0a\0b\0x", "R100\0" + LEGACY + "\0", "R100\0" + LEGACY, "R100", "R10a\0a\0b\0"]) {
      expect(() => exactRelocations(raw)).toThrow();
    }
  });
});

describe("parseNameStatusZ", () => {
  test("classifies modified, added, renamed and copied entries", () => {
    const raw = [
      "M", "src/desktop/pure/cards.ts",
      "A", "src/desktop/pure/new.ts",
      "R100", "src/desktop/pure/old.ts", "src/desktop/pure/renamed.ts",
      "C075", "src/desktop/pure/cards.ts", "src/desktop/pure/copy.ts",
      "T", "src/desktop/pure/typed.ts",
      "D", "src/desktop/pure/gone.ts",
      "",
    ].join("\0");
    expect(parseNameStatusZ(raw)).toEqual({
      added: ["src/desktop/pure/copy.ts", "src/desktop/pure/new.ts", "src/desktop/pure/renamed.ts"],
      modified: ["src/desktop/pure/cards.ts", "src/desktop/pure/typed.ts"],
    });
  });
  test("excludes tests and non-pure paths, dedupes, and never lists a file as both", () => {
    const raw = ["M", "src/desktop/pure/b.ts", "M", "src/desktop/pure/a.test.ts", "A", "src/desktop/pure/b.ts", "M", "src/desktop/api/x.ts", "M", "src/desktop/pure/a.ts", "M", "src/desktop/pure/a.ts"].join("\0");
    expect(parseNameStatusZ(raw)).toEqual({ added: ["src/desktop/pure/b.ts"], modified: ["src/desktop/pure/a.ts"] });
  });
  test("paths with spaces, tabs and newlines stay whole", () => {
    expect(parseNameStatusZ("M\0src/desktop/pure/a b\tc.ts\0").modified).toEqual(["src/desktop/pure/a b\tc.ts"]);
  });
  test("empty output has no entries", () => {
    expect(parseNameStatusZ("")).toEqual({ added: [], modified: [] });
    expect(parseNameStatusZ("\0")).toEqual({ added: [], modified: [] });
  });
  test("unknown statuses and truncated entries fail closed", () => {
    for (const raw of ["X\0src/desktop/pure/a.ts\0", "M\0", "M", "R100\0src/desktop/pure/a.ts\0", "R100\0src/desktop/pure/a.ts", "MM\0src/desktop/pure/a.ts\0", "src/desktop/pure/a.ts\0"]) {
      expect(() => parseNameStatusZ(raw)).toThrow();
    }
  });
});

describe("parseHunkRanges", () => {
  test("single-line, multi-line and multi-hunk headers", () => {
    const diff = [
      "diff --git a/src/desktop/pure/cards.ts b/src/desktop/pure/cards.ts",
      "--- a/src/desktop/pure/cards.ts",
      "+++ b/src/desktop/pure/cards.ts",
      "@@ -3 +3 @@ export function x() {",
      "-old",
      "+new",
      "@@ -10,0 +11,4 @@",
      "+a",
      "@@ -20,2 +25,1 @@",
      "+b",
    ].join("\n");
    expect(parseHunkRanges(diff)).toEqual([{ start: 3, end: 3 }, { start: 11, end: 14 }, { start: 25, end: 25 }]);
  });
  test("delete-only hunks anchor on the surviving neighbours, never line 0", () => {
    expect(parseHunkRanges("@@ -5,2 +4,0 @@\n-x\n-y\n")).toEqual([{ start: 4, end: 5 }]);
    expect(parseHunkRanges("@@ -1,3 +0,0 @@\n-x\n")).toEqual([{ start: 1, end: 1 }]);
    expect(parseHunkRanges("@@ -1 +0,0 @@")).toEqual([{ start: 1, end: 1 }]);
  });
  test("ignores @@ inside diff body lines and malformed headers", () => {
    const diff = ["@@ -1 +1 @@", "+@@ -1 +99 @@", "-@@ -1 +98 @@", " @@ -1 +97 @@", "@@ -1 +x @@", "@@ -1 +5", "@@ -1 +5 @@@", "x@@ -1 +96 @@"].join("\n");
    expect(parseHunkRanges(diff)).toEqual([{ start: 1, end: 1 }]);
  });
  test("empty and mode-only diffs have no ranges", () => {
    expect(parseHunkRanges("")).toEqual([]);
    expect(parseHunkRanges("diff --git a/x.ts b/x.ts\nold mode 100644\nnew mode 100755\n")).toEqual([]);
  });
  test("a content hunk starting at line 0 or out of safe range fails closed", () => {
    expect(() => parseHunkRanges("@@ -1 +0,2 @@")).toThrow();
    expect(() => parseHunkRanges("@@ -1 +0 @@")).toThrow();
    expect(() => parseHunkRanges("@@ -1 +99999999999999999999,1 @@")).toThrow();
  });
  test("parsing is idempotent across CRLF line endings", () => {
    expect(parseHunkRanges("@@ -1 +2,3 @@\r\n+x\r\n")).toEqual([{ start: 2, end: 4 }]);
  });
});

describe("mergeLineRanges", () => {
  test("sorts, merges overlapping and adjacent, keeps disjoint", () => {
    expect(mergeLineRanges([{ start: 10, end: 11 }, { start: 3, end: 3 }, { start: 4, end: 5 }, { start: 11, end: 12 }, { start: 20, end: 20 }, { start: 14, end: 15 }])).toEqual([
      { start: 3, end: 5 },
      { start: 10, end: 12 },
      { start: 14, end: 15 },
      { start: 20, end: 20 },
    ]);
    expect(mergeLineRanges([{ start: 1, end: 10 }, { start: 2, end: 3 }])).toEqual([{ start: 1, end: 10 }]);
    expect(mergeLineRanges([{ start: 5, end: 5 }, { start: 5, end: 5 }])).toEqual([{ start: 5, end: 5 }]);
    expect(mergeLineRanges([])).toEqual([]);
  });
  test("invalid ranges throw", () => {
    const bad: LineRange[] = [
      { start: 0, end: 1 },
      { start: -1, end: 1 },
      { start: 3, end: 2 },
      { start: 1.5, end: 2 },
      { start: 1, end: Number.NaN },
      { start: 1, end: Number.POSITIVE_INFINITY },
      { start: Number.NaN, end: 1 },
    ];
    for (const r of bad) expect(() => mergeLineRanges([{ start: 1, end: 1 }, r])).toThrow();
  });
  const range = fc.record({ start: fc.integer({ min: 1, max: 200 }), len: fc.integer({ min: 0, max: 20 }) }).map(({ start, len }) => ({ start, end: start + len }));
  const lines = (rs: readonly LineRange[]): number[] => [...new Set(rs.flatMap(r => Array.from({ length: r.end - r.start + 1 }, (_, i) => r.start + i)))].sort((a, b) => a - b);
  test("property: strictly increasing, non-adjacent, same line set, idempotent", () => {
    fc.assert(
      fc.property(fc.array(range, { maxLength: 30 }), rs => {
        const merged = mergeLineRanges(rs);
        for (const r of merged) expect(r.start).toBeLessThanOrEqual(r.end);
        merged.slice(1).forEach((r, i) => expect(r.start).toBeGreaterThan((merged[i]?.end ?? 0) + 1));
        expect(lines(merged)).toEqual(lines(rs));
        expect(mergeLineRanges(merged)).toEqual(merged);
      }),
      FC,
    );
  });
});

describe("formatMutateTargets", () => {
  const file = "src/desktop/pure/cards.ts";
  test("full files have no range suffix; ranges are merged and 1-based inclusive", () => {
    expect(formatMutateTargets(file, "full")).toEqual([file]);
    expect(formatMutateTargets(file, [{ start: 10, end: 11 }, { start: 3, end: 3 }, { start: 4, end: 4 }])).toEqual([`${file}:3-4`, `${file}:10-11`]);
    expect(formatMutateTargets(file, [])).toEqual([]);
  });
  test("rejects --mutate delimiter injection and empty paths", () => {
    for (const bad of ["", "a,b.ts", "a:1-2", "a\0.ts", "a\r.ts", "a\n.ts"]) {
      expect(() => formatMutateTargets(bad, "full")).toThrow();
      expect(() => formatMutateTargets(bad, [{ start: 1, end: 1 }])).toThrow();
    }
  });
  test("invalid ranges throw", () => {
    expect(() => formatMutateTargets(file, [{ start: 0, end: 1 }])).toThrow();
  });
  const hunk = fc.oneof(
    fc.record({ start: fc.integer({ min: 1, max: 5000 }), count: fc.integer({ min: 1, max: 50 }) }),
    fc.record({ start: fc.integer({ min: 0, max: 5000 }), count: fc.constant(0) }),
  );
  test("property: parsed hunks always format as valid path:start-end specs covering each hunk", () => {
    fc.assert(
      fc.property(fc.array(hunk, { maxLength: 20 }), hunks => {
        const diff = hunks.map(h => `@@ -1,1 +${h.start},${h.count} @@\n+x`).join("\n");
        const ranges = parseHunkRanges(diff);
        expect(ranges.length).toBe(hunks.length);
        const specs = formatMutateTargets(file, ranges);
        const parsed = specs.map(spec => {
          const m = /^src\/desktop\/pure\/cards\.ts:(\d+)-(\d+)$/.exec(spec);
          expect(m).not.toBeNull();
          const start = Number(m?.[1]);
          const end = Number(m?.[2]);
          expect(start).toBeGreaterThanOrEqual(1);
          expect(end).toBeGreaterThanOrEqual(start);
          return { start, end };
        });
        for (const h of hunks) {
          const first = Math.max(1, h.start);
          expect(parsed.some(r => r.start <= first && first <= r.end)).toBe(true);
        }
      }),
      FC,
    );
  });
});

describe("parseMutationArgs", () => {
  test("defaults to FACTONIO_BASE_REF, then HEAD", () => {
    expect(parseMutationArgs([], undefined)).toEqual({ all: false, base: "HEAD" });
    expect(parseMutationArgs([], "")).toEqual({ all: false, base: "HEAD" });
    expect(parseMutationArgs([], "origin/main")).toEqual({ all: false, base: "origin/main" });
    expect(parseMutationArgs(["--all"], undefined)).toEqual({ all: true, base: "HEAD" });
    expect(parseMutationArgs(["--all"], "origin/main")).toEqual({ all: true, base: "origin/main" });
  });
  test("--base beats FACTONIO_BASE_REF and keeps empty values for validation to reject", () => {
    expect(parseMutationArgs(["--base", "main"], "origin/main")).toEqual({ all: false, base: "main" });
    expect(parseMutationArgs(["--base=main"], "origin/main")).toEqual({ all: false, base: "main" });
    expect(parseMutationArgs(["--base", ""], "origin/main")).toEqual({ all: false, base: "" });
    expect(parseMutationArgs(["--base="], "origin/main")).toEqual({ all: false, base: "" });
  });
  test("unknown, missing, extra and conflicting flags are rejected", () => {
    const bad = [
      ["--base"],
      ["--all", "--base", "x"],
      ["--base", "x", "--all"],
      ["--all", "--base=x"],
      ["--base=x", "--all"],
      ["--all", "--all"],
      ["--base", "x", "--base", "y"],
      ["--base=x", "--base=y"],
      ["--bogus"],
      ["-a"],
      ["HEAD"],
      ["--all="],
      ["--base-ref=x"],
    ];
    for (const args of bad) expect(parseMutationArgs(args, undefined)).toBeNull();
  });
});

describe("main", () => {
  test("usage errors exit 2", () => {
    expect(main([])).toBe(2);
    expect(main(["mutation", "--bogus"])).toBe(2);
    expect(main(["mutation", "--all", "--base", "HEAD"])).toBe(2);
    expect(main(["mutation", "--base"])).toBe(2);
    expect(main(["typecheck", "--all"])).toBe(2);
    expect(main(["nope"])).toBe(2);
  });
  test("invalid base refs fail closed before git runs", () => {
    for (const args of [["--base", ""], ["--base="], ["--base", "-x"], ["--base= HEAD"], ["--base", "HEAD "]]) {
      expect(() => main(["mutation", ...args])).toThrow();
    }
  });
});

describe("scoreReport and mutationPassed", () => {
  const report = {
    files: {
      "src/desktop/pure/b.ts": { mutants: [{ status: "Killed" }, { status: "Timeout" }, { status: "Survived" }, { status: "CompileError" }] },
      "src/desktop/pure/a.ts": { mutants: [{ status: "NoCoverage" }, { status: "Ignored" }] },
    },
  };
  test("scores detected / valid mutants per file and overall", () => {
    const s = scoreReport(report);
    expect(s.files.map(f => [f.file, f.killed, f.total])).toEqual([["src/desktop/pure/a.ts", 0, 1], ["src/desktop/pure/b.ts", 2, 3]]);
    expect([s.killed, s.total, s.kill_rate]).toEqual([2, 4, 50]);
    expect(scoreReport({ files: {} })).toEqual({ files: [], killed: 0, total: 0, kill_rate: 100 });
  });
  test("malformed reports throw", () => {
    for (const bad of [null, {}, { files: [] }, { files: null }, { files: { a: {} } }, { files: { a: { mutants: 1 } } }]) expect(() => scoreReport(bad)).toThrow();
  });
  test("every mutant must be an object with a recognized status, else the report throws", () => {
    const withMutants = (mutants: unknown): unknown => ({ files: { "src/desktop/pure/x.ts": { mutants } } });
    const badMutants: unknown[] = [
      [{}], [null], [undefined], [1], ["Killed"], [[]], [{ status: null }], [{ status: 1 }], [{ status: "" }],
      [{ status: "Bogus" }], [{ status: "killed" }], [{ status: "Killed " }], [{ status: "Killed" }, { status: "Bogus" }],
    ];
    for (const mutants of badMutants) expect(() => scoreReport(withMutants(mutants))).toThrow(/invalid status/);
    for (const entry of [null, 1, "x", [], [{ status: "Killed" }]]) expect(() => scoreReport({ files: { "src/desktop/pure/x.ts": entry } })).toThrow(/no mutants array/);
    for (const files of [1, "x", true]) expect(() => scoreReport({ files })).toThrow(/no files object/);
  });
  test("every recognized status scores; excluded ones and empty mutant lists still allow zero mutants", () => {
    const all = ["Killed", "Timeout", "Survived", "NoCoverage", "CompileError", "RuntimeError", "Ignored", "Pending"].map(status => ({ status }));
    expect(scoreReport({ files: { "src/desktop/pure/x.ts": { mutants: all } } })).toMatchObject({ killed: 2, total: 4, kill_rate: 50 });
    const excluded = scoreReport({ files: { "src/desktop/pure/x.ts": { mutants: all.slice(4) } } });
    expect([excluded.total, excluded.kill_rate]).toEqual([0, 100]);
    const empty = scoreReport({ files: { "src/desktop/pure/x.ts": { mutants: [] } } });
    expect(mutationPassed(0, empty, true)).toBe(true);
    expect(mutationPassed(0, empty, false)).toBe(false);
  });
  test("full mode fails closed on zero mutants, nonzero exit or a low kill rate", () => {
    expect(mutationPassed(0, summary(8, 10))).toBe(true);
    expect(mutationPassed(0, summary(7, 10))).toBe(false);
    expect(mutationPassed(1, summary(10, 10))).toBe(false);
    expect(mutationPassed(0, summary(0, 0))).toBe(false);
    expect(mutationPassed(0, summary(0, 0), false)).toBe(false);
  });
  test("changed mode allows zero mutants only when Stryker exited 0", () => {
    expect(mutationPassed(0, summary(0, 0), true)).toBe(true);
    expect(mutationPassed(1, summary(0, 0), true)).toBe(false);
    expect(mutationPassed(2, summary(0, 0), true)).toBe(false);
    expect(mutationPassed(0, summary(7, 10), true)).toBe(false);
    expect(mutationPassed(0, summary(8, 10), true)).toBe(true);
    expect(mutationPassed(1, summary(10, 10), true)).toBe(false);
  });
  test("property: pass iff exit 0, kill rate >= 80 and (mutants or allowed)", () => {
    fc.assert(
      fc.property(fc.integer({ min: -1, max: 3 }), fc.integer({ min: 0, max: 50 }), fc.integer({ min: 0, max: 50 }), fc.boolean(), (exit, a, b, allow) => {
        const s = summary(Math.min(a, b), Math.max(a, b));
        expect(mutationPassed(exit, s, allow)).toBe(exit === 0 && (s.total > 0 || allow) && s.kill_rate >= 80);
      }),
      FC,
    );
  });
});

// Real temporary git repositories ----------------------------------------------------------------

const GIT_ENV = (() => {
  const env: Record<string, string | undefined> = {
    ...process.env,
    GIT_AUTHOR_NAME: "t",
    GIT_AUTHOR_EMAIL: "t@example.invalid",
    GIT_COMMITTER_NAME: "t",
    GIT_COMMITTER_EMAIL: "t@example.invalid",
    GIT_CONFIG_GLOBAL: "/dev/null",
    GIT_CONFIG_NOSYSTEM: "1",
  };
  for (const key of ["GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE"]) delete env[key];
  return env;
})();

function sh(repo: string, ...args: string[]): void {
  const proc = Bun.spawnSync(["git", ...args], { cwd: repo, env: GIT_ENV, stdin: "ignore", stdout: "pipe", stderr: "pipe" });
  if (proc.exitCode !== 0) throw new Error(`git ${args.join(" ")}: ${proc.stderr.toString()}`);
}

function write(repo: string, rel: string, body: string): void {
  mkdirSync(dirname(join(repo, rel)), { recursive: true });
  writeFileSync(join(repo, rel), body);
}

const numbered = (n: number): string => Array.from({ length: n }, (_, i) => `export const v${i + 1} = ${i + 1};\n`).join("");
const edit = (n: number, changed: readonly number[]): string =>
  Array.from({ length: n }, (_, i) => (changed.includes(i + 1) ? `export const v${i + 1} = -${i + 1};\n` : `export const v${i + 1} = ${i + 1};\n`)).join("");

const CARDS = "src/desktop/pure/cards.ts";
const PROBE = "src/desktop/pure/probe.ts";

/** A repo whose initial commit holds cards.ts (20 lines), a test file, and an api module. */
function withRepo(body: (repo: string) => void): void {
  const repo = mkdtempSync(join(tmpdir(), "factonio-desktop-gate-test-"));
  try {
    sh(repo, "init", "-q", "-b", "main");
    sh(repo, "config", "core.fileMode", "true");
    write(repo, CARDS, numbered(20));
    write(repo, "src/desktop/pure/cards.test.ts", "test\n");
    write(repo, "src/desktop/api/client.ts", "x\n");
    sh(repo, "add", "-A");
    sh(repo, "commit", "-q", "-m", "init");
    body(repo);
  } finally {
    rmSync(repo, { recursive: true, force: true });
  }
}

describe("changedPureTargets (temporary git repos)", () => {
  test("clean tree has no targets", () => {
    withRepo(repo => expect(changedPureTargets("HEAD", repo)).toEqual([]));
  });
  test("modified file, single hunk (uncommitted)", () => {
    withRepo(repo => {
      write(repo, CARDS, edit(20, [3]));
      expect(changedPureTargets("HEAD", repo)).toEqual([`${CARDS}:3-3`]);
    });
  });
  test("multiple hunks, merged when adjacent, against a committed branch base", () => {
    withRepo(repo => {
      sh(repo, "checkout", "-q", "-b", "feature");
      write(repo, CARDS, edit(20, [3, 10, 11, 12, 15]));
      sh(repo, "commit", "-q", "-am", "edit");
      expect(changedPureTargets("main", repo)).toEqual([`${CARDS}:3-3`, `${CARDS}:10-12`, `${CARDS}:15-15`]);
      expect(changedPureTargets("HEAD", repo)).toEqual([]);
    });
  });
  test("disjoint edits stay disjoint whatever diff.interHunkContext is configured", () => {
    withRepo(repo => {
      sh(repo, "config", "diff.interHunkContext", "10");
      write(repo, CARDS, edit(20, [3, 10]));
      expect(changedPureTargets("HEAD", repo)).toEqual([`${CARDS}:3-3`, `${CARDS}:10-10`]);
    });
  });
  test("binary (-diff) attributes and textconv drivers cannot hide changed lines", () => {
    const setups: ((repo: string) => void)[] = [
      repo => write(repo, ".gitattributes", "src/desktop/pure/*.ts -diff\n"),
      repo => write(repo, ".gitattributes", "src/desktop/pure/*.ts binary\n"),
      repo => {
        write(repo, ".gitattributes", "src/desktop/pure/*.ts diff=hide\n");
        sh(repo, "config", "diff.hide.textconv", "true");
      },
    ];
    for (const setup of setups) {
      withRepo(repo => {
        write(repo, PROBE, "export const answer = 1;\n");
        sh(repo, "add", "-A");
        sh(repo, "commit", "-q", "-m", "probe");
        setup(repo);
        write(repo, PROBE, "export const answer = 2;\n");
        expect(changedPureTargets("HEAD", repo)).toEqual([`${PROBE}:1-1`]);
        chmodSync(join(repo, PROBE), 0o755);
        write(repo, PROBE, "export const answer = 1;\n");
        expect(changedPureTargets("HEAD", repo)).toEqual([]);
      });
    }
  });
  test("diff.relative, diff.external, diff.noprefix and GIT_DIFF_OPTS / GIT_EXTERNAL_DIFF stay isolated", () => {
    withRepo(repo => {
      for (const [key, value] of [["diff.relative", "true"], ["diff.external", "true"], ["diff.noprefix", "true"], ["diff.suppressBlankEmpty", "true"], ["diff.interHunkContext", "10"]] as const) {
        sh(repo, "config", key, value);
      }
      const saved = { opts: process.env["GIT_DIFF_OPTS"], ext: process.env["GIT_EXTERNAL_DIFF"] };
      process.env["GIT_DIFF_OPTS"] = "--unified=3";
      process.env["GIT_EXTERNAL_DIFF"] = "true";
      try {
        write(repo, CARDS, edit(20, [3, 10]));
        expect(changedPureTargets("HEAD", repo)).toEqual([`${CARDS}:3-3`, `${CARDS}:10-10`]);
      } finally {
        for (const [key, value] of [["GIT_DIFF_OPTS", saved.opts], ["GIT_EXTERNAL_DIFF", saved.ext]] as const) {
          if (value === undefined) delete process.env[key];
          else process.env[key] = value;
        }
      }
    });
  });
  test("merge-base, not the base tip: base-side edits are ignored", () => {
    withRepo(repo => {
      sh(repo, "checkout", "-q", "-b", "feature");
      write(repo, CARDS, edit(20, [5]));
      sh(repo, "commit", "-q", "-am", "feature");
      sh(repo, "checkout", "-q", "main");
      write(repo, "src/desktop/pure/mainonly.ts", "x\n");
      sh(repo, "add", "-A");
      sh(repo, "commit", "-q", "-m", "main");
      sh(repo, "checkout", "-q", "feature");
      expect(changedPureTargets("main", repo)).toEqual([`${CARDS}:5-5`]);
    });
  });
  test("delete-only hunks anchor on surviving neighbours, including the top of the file", () => {
    withRepo(repo => {
      const lines = numbered(20).split("\n");
      write(repo, CARDS, [...lines.slice(0, 7), ...lines.slice(9)].join("\n"));
      expect(changedPureTargets("HEAD", repo)).toEqual([`${CARDS}:7-8`]);
      write(repo, CARDS, lines.slice(2).join("\n"));
      expect(changedPureTargets("HEAD", repo)).toEqual([`${CARDS}:1-1`]);
    });
  });
  test("added (staged and committed), renamed and untracked files are full-file targets", () => {
    withRepo(repo => {
      sh(repo, "checkout", "-q", "-b", "feature");
      write(repo, "src/desktop/pure/committed.ts", "a\n");
      sh(repo, "add", "-A");
      sh(repo, "commit", "-q", "-m", "add");
      write(repo, "src/desktop/pure/staged.ts", "b\n");
      sh(repo, "add", "src/desktop/pure/staged.ts");
      write(repo, "src/desktop/pure/untracked.ts", "c\n");
      write(repo, "src/desktop/pure/untracked.test.ts", "c\n");
      sh(repo, "mv", CARDS, "src/desktop/pure/renamed.ts");
      expect(changedPureTargets("main", repo)).toEqual([
        "src/desktop/pure/committed.ts",
        "src/desktop/pure/renamed.ts",
        "src/desktop/pure/staged.ts",
        "src/desktop/pure/untracked.ts",
      ]);
    });
  });
  test("mode-only, test-only, non-pure and deleted changes have no targets", () => {
    withRepo(repo => {
      chmodSync(join(repo, CARDS), 0o755);
      write(repo, "src/desktop/pure/cards.test.ts", "changed\n");
      write(repo, "src/desktop/api/client.ts", "changed\n");
      write(repo, "src/desktop/pure/nested/deep.ts", "x\n");
      expect(changedPureTargets("HEAD", repo)).toEqual([]);
      rmSync(join(repo, CARDS));
      expect(changedPureTargets("HEAD", repo)).toEqual([]);
    });
  });
  test("paths that would inject --mutate delimiters fail closed", () => {
    withRepo(repo => {
      write(repo, "src/desktop/pure/a,b.ts", "x\n");
      expect(() => changedPureTargets("HEAD", repo)).toThrow();
    });
  });
  test("invalid and unresolvable base refs fail closed", () => {
    withRepo(repo => {
      write(repo, CARDS, edit(20, [3]));
      for (const base of ["", " HEAD", "HEAD ", "-x", "--all", "no-such-ref"]) expect(() => changedPureTargets(base, repo)).toThrow();
    });
  });
});

/** A feature branch that committed `git mv desktop-src src/desktop` on top of a legacy-layout main. */
function withRelocatedRepo(body: (repo: string) => void): void {
  const repo = mkdtempSync(join(tmpdir(), "factonio-desktop-gate-test-"));
  try {
    sh(repo, "init", "-q", "-b", "main");
    write(repo, "desktop-src/pure/cards.ts", numbered(20));
    write(repo, "desktop-src/pure/other.ts", "export const o = 1;\n");
    write(repo, "desktop-src/pure/cards.test.ts", "test\n");
    write(repo, "desktop-src/api/client.ts", "export const c = 1;\n");
    sh(repo, "add", "-A");
    sh(repo, "commit", "-q", "-m", "init");
    sh(repo, "checkout", "-q", "-b", "feature");
    mkdirSync(join(repo, "src"));
    sh(repo, "mv", "desktop-src", "src/desktop");
    body(repo);
  } finally {
    rmSync(repo, { recursive: true, force: true });
  }
}

const commitAll = (repo: string): void => {
  sh(repo, "add", "-A");
  sh(repo, "commit", "-q", "-m", "change");
};

describe("changedPureTargets: desktop-src/ -> src/desktop/ relocation guard (temporary git repos)", () => {
  const OTHER = "src/desktop/pure/other.ts";
  test("a committed byte-identical relocation mutates nothing", () => {
    withRelocatedRepo(repo => {
      commitAll(repo);
      expect(changedPureTargets("main", repo)).toEqual([]);
    });
  });
  test("a relocated file changed in a later commit, or with < 100% similarity, is a full-file target", () => {
    withRelocatedRepo(repo => {
      commitAll(repo);
      write(repo, CARDS, edit(20, [3]));
      commitAll(repo);
      expect(changedPureTargets("main", repo)).toEqual([CARDS]);
    });
    withRelocatedRepo(repo => {
      write(repo, CARDS, edit(20, [3]));
      commitAll(repo);
      expect(changedPureTargets("main", repo)).toEqual([CARDS]);
    });
  });
  test("reordered lines are a change, not an exact relocation", () => {
    withRelocatedRepo(repo => {
      const lines = numbered(20).split("\n");
      write(repo, CARDS, [lines[1], lines[0], ...lines.slice(2)].join("\n"));
      commitAll(repo);
      expect(changedPureTargets("main", repo)).toEqual([CARDS]);
    });
  });
  test("a basename change, a move from api/ into pure/ and a new pure file are full-file targets", () => {
    withRelocatedRepo(repo => {
      sh(repo, "mv", OTHER, "src/desktop/pure/renamed.ts");
      sh(repo, "mv", "src/desktop/api/client.ts", "src/desktop/pure/client.ts");
      write(repo, "src/desktop/pure/fresh.ts", "export const f = 1;\n");
      commitAll(repo);
      expect(changedPureTargets("main", repo)).toEqual(["src/desktop/pure/client.ts", "src/desktop/pure/fresh.ts", "src/desktop/pure/renamed.ts"]);
    });
  });
  test("a later rename inside src/desktop/pure/ is a full-file target", () => {
    withRelocatedRepo(repo => {
      commitAll(repo);
      sh(repo, "mv", OTHER, "src/desktop/pure/moved.ts");
      commitAll(repo);
      expect(changedPureTargets("main", repo)).toEqual(["src/desktop/pure/moved.ts"]);
    });
  });
  test("working-tree, staged and untracked changes to a relocated file keep it a full-file target", () => {
    withRelocatedRepo(repo => {
      commitAll(repo);
      write(repo, CARDS, edit(20, [3]));
      expect(changedPureTargets("main", repo)).toEqual([CARDS]);
      sh(repo, "add", CARDS);
      expect(changedPureTargets("main", repo)).toEqual([CARDS]);
      sh(repo, "checkout", "-q", "HEAD", "--", CARDS);
      expect(changedPureTargets("main", repo)).toEqual([]);
      sh(repo, "rm", "-q", "--cached", OTHER);
      expect(changedPureTargets("main", repo)).toEqual([OTHER]);
    });
  });
  test("an uncommitted (index-only) relocation is not trusted", () => {
    withRelocatedRepo(repo => {
      expect(changedPureTargets("main", repo)).toEqual([CARDS, OTHER]);
    });
  });
});
