// Read-only Desktop verification runner: `bun tools/desktop/desktop-gate.ts <gate>`, or
// `bun tools/desktop/desktop-gate.ts mutation [--all | --base <ref>]`.
//
// With a local `node_modules/` (dev, CI) read-only tools run in the checkout. Without one (a
// tracked-only checkout such as the harness dogfood copy) `bun install --frozen-lockfile` is cached
// out of tree under os.tmpdir() keyed by sha256(bun.lock). Gates that write scratch files (jscpd,
// Stryker), and every gate without a local install, run in a temp staging dir holding copies of
// their inputs and a `node_modules` link; the staging dir is removed afterwards. Either way the
// checkout is never written, except a command's declared `sarif` report under the gitignored `build/`.
import { createHash, randomBytes } from "node:crypto";
import { cpSync, existsSync, mkdirSync, mkdtempSync, readFileSync, renameSync, rmSync, symlinkSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";

const ROOT = resolve(dirname(import.meta.path), "..", "..");
const PURE_SOURCE_RE = /^src\/desktop\/pure\/[^/]+\.ts$/;
const TEST_RE = /\.test\.ts$/;
export const MIN_KILL_RATE = 80;

interface Command {
  /** Executable under node_modules/.bin, or `bun` for the running Bun itself. */
  readonly bin: string;
  readonly args: readonly string[];
  /** Repo-relative file (under `build/`) that receives the command's stdout, a SARIF 2.1.0 log, instead of the console. */
  readonly sarif?: string;
}

interface Gate {
  /** Run in order; every command runs and the gate fails if any of them fails. */
  readonly commands: readonly Command[];
  /** Repo-relative files and directories the tool reads. */
  readonly inputs: readonly string[];
  /** Repo-relative inputs copied into a staging copy only when present (the tool fails closed on absence). */
  readonly optionalInputs?: readonly string[];
  /** Always run in a staging copy (the tool writes scratch files into its cwd). */
  readonly stage?: boolean;
}

export const GATES: Readonly<Record<string, Gate>> = {
  typecheck: {
    commands: [{ bin: "tsrs", args: ["--noEmit", "-p", "tsconfig.json"] }],
    inputs: ["package.json", "tsconfig.json", "src/desktop", "tools/desktop"],
  },
  lint: {
    commands: [{ bin: "oxlint", args: ["-c", ".oxlintrc.json", "--deny-warnings", "src/desktop", "tools/desktop"] }],
    inputs: [".oxlintrc.json", "src/desktop", "tools/desktop"],
  },
  // Structural limits (max-params, max-depth, max-lines-per-function) on production `src/desktop/` code only.
  structure: {
    commands: [{
      bin: "oxlint",
      args: [
        "-c", ".factonio/oxlint-structure.json", "--deny-warnings", "--ignore-pattern", "src/desktop/test/**",
        "--ignore-pattern", "**/*.test.ts", "--ignore-pattern", "**/*.test.tsx", "--format", "sarif", "src/desktop",
      ],
      sarif: "build/factonio/structure-js.sarif",
    }],
    inputs: [".factonio/oxlint-structure.json", "src/desktop"],
  },
  arch: {
    commands: [
      { bin: "depcruise", args: ["--config", ".dependency-cruiser.cjs", "src/desktop"] },
      // @hermes/plugin-sdk type-only vs runtime imports, which depcruise cannot resolve.
      { bin: "bun", args: ["tools/desktop/desktop-sdk-imports.ts"] },
      // Last, so the earlier tools' exit codes win: No-Mirror Static Check + pure LOC ratchet.
      { bin: "bun", args: ["tools/desktop/desktop-mirror-check.ts"] },
    ],
    inputs: [
      ".dependency-cruiser.cjs", "package.json", "tsconfig.json", "src/desktop",
      "tools/desktop/desktop-sdk-imports.ts", "tools/desktop/desktop-mirror-check.ts", "tools/desktop/oxc-ast.ts",
    ],
    optionalInputs: [".factonio/frontend_mirror_baseline.json"],
  },
  test: {
    commands: [{ bin: "bun", args: ["test", "src/desktop/pure", "src/desktop/test", "tools/desktop"] }],
    // The baseline is required here: desktop-mirror-check.test.ts asserts the committed file is canonical.
    inputs: ["package.json", "tsconfig.json", "src/desktop", "tools/desktop", ".factonio/frontend_mirror_baseline.json"],
  },
  health: {
    commands: [{
      bin: "jscpd",
      args: [
        "src/desktop", "--threshold", "5", "--format", "typescript,tsx", "--formats-exts", "typescript:ts;tsx:tsx",
        "--ignore", "**/*.test.ts,**/*.test.tsx,src/desktop/test/**", "--max-lines", "100000", "--max-size", "10mb", "--reporters", "console",
        "--output", "jscpd-report",
      ],
    }],
    inputs: ["src/desktop"],
    stage: true,
  },
};

function run(bin: string, args: readonly string[], cwd: string): number {
  const proc = Bun.spawnSync([bin, ...args], { cwd, stdin: "ignore", stdout: "inherit", stderr: "inherit" });
  return proc.exitCode ?? 1;
}

/** `run`, with stdout written to the repo-relative `sarif` file in the checkout (always rewritten). */
function runToSarif(bin: string, args: readonly string[], cwd: string, sarif: string): number {
  const proc = Bun.spawnSync([bin, ...args], { cwd, stdin: "ignore", stdout: "pipe", stderr: "inherit" });
  const out = join(ROOT, sarif);
  mkdirSync(dirname(out), { recursive: true });
  writeFileSync(out, proc.stdout);
  const code = proc.exitCode ?? 1;
  console.log(`desktop-gate: exit ${code}, SARIF written to ${sarif}`);
  return code;
}

/** `node_modules` for the committed lockfile, installed once per lockfile hash outside the checkout. */
function cachedNodeModules(): string {
  const lock = readFileSync(join(ROOT, "bun.lock"));
  const key = createHash("sha256").update(lock).digest("hex").slice(0, 16);
  const base = join(tmpdir(), "factonio-desktop-deps");
  const dir = join(base, key);
  if (existsSync(join(dir, "node_modules"))) return join(dir, "node_modules");
  mkdirSync(base, { recursive: true });
  const work = `${dir}.tmp-${process.pid}-${randomBytes(4).toString("hex")}`;
  try {
    mkdirSync(work);
    cpSync(join(ROOT, "package.json"), join(work, "package.json"));
    cpSync(join(ROOT, "bun.lock"), join(work, "bun.lock"));
    const code = run(process.execPath, ["install", "--frozen-lockfile", "--ignore-scripts"], work);
    if (code !== 0) throw new Error(`bun install --frozen-lockfile failed (exit ${code})`);
    try {
      renameSync(work, dir);
    } catch (err) {
      // A concurrent run published the same lockfile's install first.
      if (!existsSync(join(dir, "node_modules"))) throw err;
    }
  } finally {
    rmSync(work, { recursive: true, force: true });
  }
  return join(dir, "node_modules");
}

function localNodeModules(): string | undefined {
  const local = join(ROOT, "node_modules");
  return existsSync(join(local, ".bin")) ? local : undefined;
}

function binPath(modules: string, bin: string): string {
  return bin === "bun" ? process.execPath : join(modules, ".bin", bin);
}

/** Copy every `inputs` entry (missing ones throw) and each existing `optional` entry from `root` into `stage`. */
export function copyInputs(root: string, stage: string, inputs: readonly string[], optional: readonly string[] = []): void {
  for (const rel of inputs) {
    if (!existsSync(join(root, rel))) throw new Error(`missing gate input: ${rel}`);
  }
  for (const rel of [...inputs, ...optional.filter(o => existsSync(join(root, o)))]) {
    cpSync(join(root, rel), join(stage, rel), { recursive: true });
  }
}

/** Run `body` in a fresh temp dir holding copies of the inputs and a `node_modules` link; always removed. */
function withStage<T>(inputs: readonly string[], modules: string, body: (stage: string) => T, optional: readonly string[] = []): T {
  const stage = mkdtempSync(join(tmpdir(), "factonio-desktop-gate-"));
  try {
    copyInputs(ROOT, stage, inputs, optional);
    symlinkSync(modules, join(stage, "node_modules"), "dir");
    return body(stage);
  } finally {
    rmSync(stage, { recursive: true, force: true });
  }
}

function runCommand(c: Command, modules: string, cwd: string): number {
  const bin = binPath(modules, c.bin);
  return c.sarif === undefined ? run(bin, c.args, cwd) : runToSarif(bin, c.args, cwd, c.sarif);
}

function runAll(commands: readonly Command[], modules: string, cwd: string): number {
  const codes = commands.map(c => runCommand(c, modules, cwd));
  return codes.find(code => code !== 0) ?? 0;
}

function runGate(gate: Gate): number {
  const local = localNodeModules();
  if (local !== undefined && gate.stage !== true) return runAll(gate.commands, local, ROOT);
  const modules = local ?? cachedNodeModules();
  return withStage(gate.inputs, modules, stage => runAll(gate.commands, modules, stage), gate.optionalInputs);
}

// Differential mutation gate ------------------------------------------------------------------

/** 1-based inclusive line range, passed to Stryker as `path:start-end`. */
export interface LineRange {
  readonly start: number;
  readonly end: number;
}

/** `--all` targets: the `mutate` globs of stryker.config.mjs. */
export const ALL_MUTATE_SPECS: readonly string[] = ["src/desktop/pure/*.ts", "!src/desktop/pure/*.test.ts"];

/** Fail closed on refs git could read as an option or that differ from their trimmed form. */
export function validateBaseRef(base: string): string {
  if (base === "" || base.trim() !== base || base.startsWith("-")) {
    throw new Error(`base ref must be non-empty, trimmed and must not start with '-': ${JSON.stringify(base)}`);
  }
  return base;
}

/** Production pure-core modules (never tests) among repo-relative paths, sorted and unique. */
export function pureTargets(paths: readonly string[]): string[] {
  return [...new Set(paths.filter(p => PURE_SOURCE_RE.test(p) && !TEST_RE.test(p)))].sort();
}

function token(tokens: readonly string[], i: number): string {
  const value = tokens[i];
  if (value === undefined || value === "") throw new Error("truncated git diff --name-status -z output");
  return value;
}

/**
 * Classify `git diff --name-status -z` entries: A, and the destination of C / R, are new files; M and T
 * are modified in place; D is gone. Any other status fails closed.
 */
export function parseNameStatusZ(raw: string): { added: string[]; modified: string[] } {
  const tokens = raw.split("\0");
  const added: string[] = [];
  const modified: string[] = [];
  let i = 0;
  while (i < tokens.length) {
    const status = tokens[i] ?? "";
    if (status === "") {
      i += 1;
    } else if (/^[CR]\d*$/.test(status)) {
      token(tokens, i + 1);
      added.push(token(tokens, i + 2));
      i += 3;
    } else if (/^[AMTD]$/.test(status)) {
      const path = token(tokens, i + 1);
      if (status === "A") added.push(path);
      else if (status !== "D") modified.push(path);
      i += 2;
    } else {
      throw new Error(`unexpected git diff --name-status entry: ${JSON.stringify(status)}`);
    }
  }
  const newFiles = pureTargets(added);
  return { added: newFiles, modified: pureTargets(modified).filter(p => !newFiles.includes(p)) };
}

const LEGACY_PURE_PREFIX = "desktop-src/pure/";
const PURE_PREFIX = "src/desktop/pure/";

/**
 * Production pure files that `git diff --name-status -z -M100% --diff-filter=R` reports as exact (`R100`)
 * relocations from `desktop-src/pure/<f>.ts` to `src/desktop/pure/<f>.ts` (same basename); every other
 * rename is ignored. Truncated output or a non-rename status throws.
 */
export function exactRelocations(raw: string): string[] {
  const tokens = raw.split("\0");
  const moved: string[] = [];
  let i = 0;
  while (i < tokens.length) {
    const status = tokens[i] ?? "";
    if (status === "") {
      i += 1;
      continue;
    }
    if (!/^R\d+$/.test(status)) throw new Error(`unexpected git diff --diff-filter=R entry: ${JSON.stringify(status)}`);
    const source = token(tokens, i + 1);
    const dest = token(tokens, i + 2);
    if (status === "R100" && dest.startsWith(PURE_PREFIX) && source === LEGACY_PURE_PREFIX + dest.slice(PURE_PREFIX.length)) moved.push(dest);
    i += 3;
  }
  return pureTargets(moved);
}

const HUNK_RE = /^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@(?:\s|$)/gm;

function hunkRange(startText: string, countText: string | undefined): LineRange {
  const start = Number(startText);
  const count = countText === undefined ? 1 : Number(countText);
  if (!Number.isSafeInteger(start) || !Number.isSafeInteger(count)) throw new Error(`hunk header out of range: +${startText},${countText}`);
  // A delete-only hunk `+N,0` sits after line N: anchor on the surviving neighbours N and N+1.
  if (count === 0) return { start: Math.max(1, start), end: start + 1 };
  if (start < 1) throw new Error(`hunk header starts before line 1: +${startText},${countText}`);
  return { start, end: start + count - 1 };
}

/** New-side line ranges of the hunk headers in a unified diff (`git diff -U0`). */
export function parseHunkRanges(diff: string): LineRange[] {
  return [...diff.matchAll(HUNK_RE)].map(m => hunkRange(m[1] ?? "", m[2]));
}

function assertRange(r: LineRange): void {
  if (!Number.isSafeInteger(r.start) || !Number.isSafeInteger(r.end) || r.start < 1 || r.end < r.start) {
    throw new Error(`invalid line range: ${JSON.stringify(r)}`);
  }
}

/** Sorted ranges with overlapping and directly adjacent ranges merged; invalid ranges throw. */
export function mergeLineRanges(ranges: readonly LineRange[]): LineRange[] {
  ranges.forEach(assertRange);
  const sorted = [...ranges].sort((a, b) => a.start - b.start || a.end - b.end);
  const merged: LineRange[] = [];
  for (const r of sorted) {
    const last = merged[merged.length - 1];
    if (last !== undefined && r.start <= last.end + 1) merged[merged.length - 1] = { start: last.start, end: Math.max(last.end, r.end) };
    else merged.push({ start: r.start, end: r.end });
  }
  return merged;
}

/** Stryker `--mutate` specs for one file: the whole file, or one `path:start-end` per merged range. */
export function formatMutateTargets(file: string, ranges: readonly LineRange[] | "full"): string[] {
  // `,` separates --mutate specs and `:` starts a range, so such paths cannot be passed safely.
  if (file === "" || /[,:\0\r\n]/.test(file)) throw new Error(`unsupported mutate path: ${JSON.stringify(file)}`);
  if (ranges === "full") return [file];
  return mergeLineRanges(ranges).map(r => `${file}:${r.start}-${r.end}`);
}

/** `mutation` CLI flags: `[]`, `[--all]`, `[--base <ref>]` or `[--base=<ref>]`; anything else is null. */
export function parseMutationArgs(rest: readonly string[], envBase: string | undefined): { all: boolean; base: string } | null {
  const fallback = envBase ? envBase : "HEAD";
  const [first, second, ...extra] = rest;
  if (first === undefined) return { all: false, base: fallback };
  if (extra.length > 0) return null;
  if (first === "--base") return second === undefined ? null : { all: false, base: second };
  if (second !== undefined) return null;
  if (first === "--all") return { all: true, base: fallback };
  if (first.startsWith("--base=")) return { all: false, base: first.slice("--base=".length) };
  return null;
}

function gitEnv(): Record<string, string | undefined> {
  // Repository-selecting variables (set inside git hooks) would override `cwd`;
  // GIT_DIFF_OPTS overrides `-U0` and GIT_EXTERNAL_DIFF replaces the patch output.
  const env: Record<string, string | undefined> = { ...process.env };
  for (const key of ["GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_DIFF_OPTS", "GIT_EXTERNAL_DIFF"]) delete env[key];
  return env;
}

function git(args: readonly string[], cwd: string = ROOT): string {
  const proc = Bun.spawnSync(["git", "--no-optional-locks", ...args], { cwd, env: gitEnv(), stdin: "ignore", stdout: "pipe", stderr: "pipe" });
  if (proc.exitCode !== 0) throw new Error(`git ${args.join(" ")} failed: ${proc.stderr.toString().trim()}`);
  return proc.stdout.toString();
}

/** Raw-source diff flags: no binary (`-diff`) attribute, textconv, external driver or config may alter hunks. */
const HUNK_DIFF_FLAGS = ["-U0", "--inter-hunk-context=0", "--text", "--no-textconv", "--no-ext-diff", "--no-color", "--no-relative", "--no-renames"];

function changedLineTargets(file: string, mergeBase: string, root: string): string[] {
  const diff = git(["--literal-pathspecs", "diff", ...HUNK_DIFF_FLAGS, "--diff-filter=AMCR", mergeBase, "--", file], root);
  return formatMutateTargets(file, parseHunkRanges(diff));
}

/** True when `file` has no index or working-tree change against HEAD (`git diff --quiet` exit 0). */
function unchangedSinceHead(file: string, root: string): boolean {
  const args = ["--no-optional-locks", "--literal-pathspecs", "diff", "--quiet", "--no-ext-diff", "--no-textconv", "HEAD", "--", file];
  const proc = Bun.spawnSync(["git", ...args], { cwd: root, env: gitEnv(), stdin: "ignore", stdout: "ignore", stderr: "pipe" });
  if (proc.exitCode === 0 || proc.exitCode === 1) return proc.exitCode === 0;
  throw new Error(`git ${args.join(" ")} failed: ${proc.stderr.toString().trim()}`);
}

/** Committed exact `desktop-src/pure/` -> `src/desktop/pure/` relocations with no later index, working-tree or untracked change. */
function untouchedRelocations(mergeBase: string, untracked: readonly string[], root: string): Set<string> {
  const raw = git(["diff", "--name-status", "-z", "--no-relative", "-M100%", "--diff-filter=R", mergeBase, "HEAD", "--", "desktop-src/pure", "src/desktop/pure"], root);
  return new Set(exactRelocations(raw).filter(f => !untracked.includes(f) && unchangedSinceHead(f, root)));
}

/**
 * Stryker `--mutate` specs for the pure-core changes since merge-base(base, HEAD), working tree included:
 * changed line ranges of modified files, whole files for added, renamed and untracked ones. Byte-identical
 * committed relocations from `desktop-src/pure/` (see `exactRelocations`) carry no change and are skipped.
 */
export function changedPureTargets(base: string, root: string = ROOT): string[] {
  const mergeBase = git(["merge-base", validateBaseRef(base), "HEAD"], root).trim();
  const status = parseNameStatusZ(git(["diff", "--name-status", "-z", "--no-relative", "--no-renames", "--diff-filter=ACMR", mergeBase, "--", "src/desktop/pure"], root));
  const untracked = git(["ls-files", "-z", "--others", "--exclude-standard", "--", "src/desktop/pure"], root).split("\0");
  const relocated = untouchedRelocations(mergeBase, untracked, root);
  const mutatable = (p: string): boolean => existsSync(join(root, p)) && !relocated.has(p);
  const full = new Set(pureTargets([...status.added, ...untracked]).filter(mutatable));
  const files = pureTargets([...full, ...status.modified]).filter(mutatable);
  return files.flatMap(file => (full.has(file) ? formatMutateTargets(file, "full") : changedLineTargets(file, mergeBase, root)));
}

export interface MutationScore {
  readonly file: string;
  readonly killed: number;
  readonly total: number;
  readonly kill_rate: number;
}

export interface MutationSummary {
  readonly files: MutationScore[];
  readonly killed: number;
  readonly total: number;
  readonly kill_rate: number;
}

const DETECTED = new Set(["Killed", "Timeout"]);
const UNDETECTED = new Set(["Survived", "NoCoverage"]);
// Valid mutation-testing-report-schema statuses excluded from the score, as in Stryker's own score.
const EXCLUDED = new Set(["CompileError", "RuntimeError", "Ignored", "Pending"]);

function isRecord(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

function mutantStatus(file: string, mutant: unknown): string {
  const status = isRecord(mutant) ? mutant["status"] : undefined;
  if (typeof status !== "string" || !(DETECTED.has(status) || UNDETECTED.has(status) || EXCLUDED.has(status))) {
    throw new Error(`mutation report entry ${file} has a mutant with invalid status: ${JSON.stringify(mutant)}`);
  }
  return status;
}

function rate(killed: number, total: number): number {
  return total === 0 ? 100 : (100 * killed) / total;
}

function fileScore(file: string, data: unknown): MutationScore {
  const mutants = isRecord(data) ? data["mutants"] : undefined;
  if (!Array.isArray(mutants)) throw new Error(`mutation report entry ${file} has no mutants array`);
  const statuses = mutants.map((m: unknown) => mutantStatus(file, m));
  const killed = statuses.filter(s => DETECTED.has(s)).length;
  const total = killed + statuses.filter(s => UNDETECTED.has(s)).length;
  return { file, killed, total, kill_rate: rate(killed, total) };
}

/** Kill rate per file and overall from a Stryker mutation-testing-report-schema JSON report. */
export function scoreReport(report: unknown): MutationSummary {
  const files = isRecord(report) ? report["files"] : undefined;
  if (!isRecord(files)) throw new Error("mutation report has no files object");
  const scores = Object.entries(files).sort(([a], [b]) => (a < b ? -1 : 1)).map(([file, data]) => fileScore(file, data));
  const killed = scores.reduce((n, s) => n + s.killed, 0);
  const total = scores.reduce((n, s) => n + s.total, 0);
  return { files: scores, killed, total, kill_rate: rate(killed, total) };
}

function strykerRun(targets: readonly string[] | undefined, modules: string, stage: string): { code: number; summary?: MutationSummary } {
  const mutate = targets === undefined ? [] : ["--mutate", targets.join(",")];
  const code = run(binPath(modules, "stryker"), ["run", "stryker.config.mjs", ...mutate], stage);
  const reportPath = join(stage, "reports", "mutation", "mutation.json");
  if (!existsSync(reportPath)) return { code };
  return { code, summary: scoreReport(JSON.parse(readFileSync(reportPath, "utf8"))) };
}

/**
 * Fail closed: Stryker's own `break` threshold and our recomputed kill rate must both pass. Zero mutants
 * pass only when allowed (changed line ranges may hold no mutable code) and Stryker still exited 0,
 * which it does only after the baseline test run passed and the report was written.
 */
export function mutationPassed(strykerExit: number, summary: MutationSummary, allowZeroMutants = false): boolean {
  return strykerExit === 0 && (summary.total > 0 || allowZeroMutants) && summary.kill_rate >= MIN_KILL_RATE;
}

function mutation(all: boolean, base: string): number {
  const mode = all ? "all" : "changed";
  const targets = all ? undefined : changedPureTargets(base);
  if (targets !== undefined && targets.length === 0) {
    console.log(JSON.stringify({ gate: "mutation", mode, base, ok: true, mutated: [], skipped: "no changed src/desktop/pure/*.ts lines" }));
    return 0;
  }
  const modules = localNodeModules() ?? cachedNodeModules();
  const inputs = ["package.json", "tsconfig.json", "stryker.config.mjs", "src/desktop"];
  const { code, summary } = withStage(inputs, modules, stage => strykerRun(targets, modules, stage));
  if (summary === undefined) {
    console.error(`desktop-gate: Stryker produced no mutation report (exit ${code})`);
    return 1;
  }
  const ok = mutationPassed(code, summary, !all);
  const mutated = targets ?? [...ALL_MUTATE_SPECS];
  console.log(JSON.stringify({ gate: "mutation", mode, base, ok, min_kill_rate: MIN_KILL_RATE, stryker_exit: code, mutated, ...summary }));
  return ok ? 0 : 1;
}

function usage(): number {
  console.error(`usage: bun tools/desktop/desktop-gate.ts <${[...Object.keys(GATES), "mutation [--all | --base <ref>]"].join("|")}>`);
  return 2;
}

export function main(argv: readonly string[]): number {
  const [name, ...rest] = argv;
  if (name === "mutation") {
    const args = parseMutationArgs(rest, process.env["FACTONIO_BASE_REF"]);
    return args === null ? usage() : mutation(args.all, args.base);
  }
  if (name === undefined || rest.length > 0) return usage();
  const gate = GATES[name];
  if (gate === undefined) {
    console.error(`desktop-gate: unknown gate '${name}'`);
    return 2;
  }
  return runGate(gate);
}

if (import.meta.main) {
  try {
    process.exit(main(Bun.argv.slice(2)));
  } catch (err) {
    console.error(`desktop-gate: ${err instanceof Error ? err.message : String(err)}`);
    process.exit(1);
  }
}
