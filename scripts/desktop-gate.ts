// Read-only Desktop verification runner: `bun scripts/desktop-gate.ts <gate> [--all]`.
//
// With a local `node_modules/` (dev, CI) read-only tools run in the checkout. Without one (a
// tracked-only checkout such as the harness dogfood copy) `bun install --frozen-lockfile` is cached
// out of tree under os.tmpdir() keyed by sha256(bun.lock). Gates that write scratch files (jscpd,
// Stryker), and every gate without a local install, run in a temp staging dir holding copies of
// their inputs and a `node_modules` link; the staging dir is removed afterwards. Either way the
// checkout is never written.
import { createHash, randomBytes } from "node:crypto";
import { cpSync, existsSync, mkdirSync, mkdtempSync, readFileSync, renameSync, rmSync, symlinkSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";

const ROOT = resolve(dirname(import.meta.path), "..");
const PURE_SOURCE_RE = /^desktop-src\/pure\/[^/]+\.ts$/;
const TEST_RE = /\.test\.ts$/;
export const MIN_KILL_RATE = 80;

interface Command {
  /** Executable under node_modules/.bin, or `bun` for the running Bun itself. */
  readonly bin: string;
  readonly args: readonly string[];
}

interface Gate {
  /** Run in order; every command runs and the gate fails if any of them fails. */
  readonly commands: readonly Command[];
  /** Repo-relative files and directories the tool reads. */
  readonly inputs: readonly string[];
  /** Always run in a staging copy (the tool writes scratch files into its cwd). */
  readonly stage?: boolean;
}

export const GATES: Readonly<Record<string, Gate>> = {
  typecheck: {
    commands: [{ bin: "tsrs", args: ["--noEmit", "-p", "tsconfig.json"] }],
    inputs: ["package.json", "tsconfig.json", "desktop-src", "scripts"],
  },
  lint: {
    commands: [{ bin: "oxlint", args: ["-c", ".oxlintrc.json", "--deny-warnings", "desktop-src", "scripts"] }],
    inputs: [".oxlintrc.json", "desktop-src", "scripts"],
  },
  arch: {
    commands: [
      { bin: "depcruise", args: ["--config", ".dependency-cruiser.cjs", "desktop-src"] },
      // @hermes/plugin-sdk type-only vs runtime imports, which depcruise cannot resolve.
      { bin: "bun", args: ["scripts/desktop-sdk-imports.ts"] },
    ],
    inputs: [".dependency-cruiser.cjs", "package.json", "tsconfig.json", "desktop-src", "scripts/desktop-sdk-imports.ts"],
  },
  test: {
    commands: [{ bin: "bun", args: ["test", "desktop-src/pure", "scripts"] }],
    inputs: ["package.json", "tsconfig.json", "desktop-src", "scripts"],
  },
  health: {
    commands: [{
      bin: "jscpd",
      args: [
        "desktop-src", "--threshold", "5", "--format", "typescript,tsx", "--formats-exts", "typescript:ts;tsx:tsx",
        "--ignore", "**/*.test.ts", "--max-lines", "100000", "--max-size", "10mb", "--reporters", "console",
        "--output", "jscpd-report",
      ],
    }],
    inputs: ["desktop-src"],
    stage: true,
  },
};

function run(bin: string, args: readonly string[], cwd: string): number {
  const proc = Bun.spawnSync([bin, ...args], { cwd, stdin: "ignore", stdout: "inherit", stderr: "inherit" });
  return proc.exitCode ?? 1;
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

/** Run `body` in a fresh temp dir holding copies of `inputs` and a `node_modules` link; always removed. */
function withStage<T>(inputs: readonly string[], modules: string, body: (stage: string) => T): T {
  const stage = mkdtempSync(join(tmpdir(), "factonio-desktop-gate-"));
  try {
    for (const rel of inputs) {
      const src = join(ROOT, rel);
      if (!existsSync(src)) throw new Error(`missing gate input: ${rel}`);
      cpSync(src, join(stage, rel), { recursive: true });
    }
    symlinkSync(modules, join(stage, "node_modules"), "dir");
    return body(stage);
  } finally {
    rmSync(stage, { recursive: true, force: true });
  }
}

function runAll(commands: readonly Command[], modules: string, cwd: string): number {
  const codes = commands.map(c => run(binPath(modules, c.bin), c.args, cwd));
  return codes.find(code => code !== 0) ?? 0;
}

function runGate(gate: Gate): number {
  const local = localNodeModules();
  if (local !== undefined && gate.stage !== true) return runAll(gate.commands, local, ROOT);
  const modules = local ?? cachedNodeModules();
  return withStage(gate.inputs, modules, stage => runAll(gate.commands, modules, stage));
}

// Differential mutation gate ------------------------------------------------------------------

function git(args: readonly string[]): string {
  const proc = Bun.spawnSync(["git", "--no-optional-locks", ...args], { cwd: ROOT, stdin: "ignore", stdout: "pipe", stderr: "pipe" });
  if (proc.exitCode !== 0) throw new Error(`git ${args.join(" ")} failed: ${proc.stderr.toString().trim()}`);
  return proc.stdout.toString();
}

/** Production pure-core modules (never tests) among repo-relative paths, sorted and unique. */
export function pureTargets(paths: readonly string[]): string[] {
  return [...new Set(paths.filter(p => PURE_SOURCE_RE.test(p) && !TEST_RE.test(p)))].sort();
}

/** Pure-core modules added, copied, modified or renamed since merge-base(base, HEAD), plus untracked ones. */
function changedPureFiles(base: string): string[] {
  if (base === "" || base.startsWith("-")) throw new Error(`base ref must be non-empty and must not start with '-': ${JSON.stringify(base)}`);
  const mergeBase = git(["merge-base", base, "HEAD"]).trim();
  const changed = git(["diff", "--name-only", "-z", "--diff-filter=ACMR", mergeBase, "--", "desktop-src/pure"]);
  const untracked = git(["ls-files", "-z", "--others", "--exclude-standard", "--", "desktop-src/pure"]);
  return pureTargets(`${changed}\0${untracked}`.split("\0")).filter(p => existsSync(join(ROOT, p)));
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
// CompileError / RuntimeError / Ignored mutants are invalid and excluded, as in Stryker's score.
const UNDETECTED = new Set(["Survived", "NoCoverage"]);

function rate(killed: number, total: number): number {
  return total === 0 ? 100 : (100 * killed) / total;
}

function fileScore(file: string, data: unknown): MutationScore {
  const mutants: unknown = (data as { mutants?: unknown } | null)?.mutants;
  if (!Array.isArray(mutants)) throw new Error(`mutation report entry ${file} has no mutants array`);
  const statuses = mutants.map(m => String((m as { status?: unknown } | null)?.status));
  const killed = statuses.filter(s => DETECTED.has(s)).length;
  const total = killed + statuses.filter(s => UNDETECTED.has(s)).length;
  return { file, killed, total, kill_rate: rate(killed, total) };
}

/** Kill rate per file and overall from a Stryker mutation-testing-report-schema JSON report. */
export function scoreReport(report: unknown): MutationSummary {
  const files: unknown = (report as { files?: unknown } | null)?.files;
  if (files === null || typeof files !== "object" || Array.isArray(files)) throw new Error("mutation report has no files object");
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

/** Fail closed: Stryker's own `break` threshold and our recomputed kill rate must both pass. */
export function mutationPassed(strykerExit: number, summary: MutationSummary): boolean {
  return strykerExit === 0 && summary.total > 0 && summary.kill_rate >= MIN_KILL_RATE;
}

function mutation(all: boolean): number {
  const base = process.env["FACTONIO_BASE_REF"] || "HEAD";
  const mode = all ? "all" : "changed";
  const targets = all ? undefined : changedPureFiles(base);
  if (targets !== undefined && targets.length === 0) {
    console.log(JSON.stringify({ gate: "mutation", mode, base, ok: true, mutated: [], skipped: "no changed desktop-src/pure/*.ts modules" }));
    return 0;
  }
  const modules = localNodeModules() ?? cachedNodeModules();
  const inputs = ["package.json", "tsconfig.json", "stryker.config.mjs", "desktop-src"];
  const { code, summary } = withStage(inputs, modules, stage => strykerRun(targets, modules, stage));
  if (summary === undefined) {
    console.error(`desktop-gate: Stryker produced no mutation report (exit ${code})`);
    return 1;
  }
  const ok = mutationPassed(code, summary);
  console.log(JSON.stringify({ gate: "mutation", mode, base, ok, min_kill_rate: MIN_KILL_RATE, stryker_exit: code, ...summary }));
  return ok ? 0 : 1;
}

export function main(argv: readonly string[]): number {
  const [name, ...rest] = argv;
  const flagsOk = name === "mutation" ? rest.length === 0 || (rest.length === 1 && rest[0] === "--all") : rest.length === 0;
  if (name === undefined || !flagsOk) {
    console.error(`usage: bun scripts/desktop-gate.ts <${[...Object.keys(GATES), "mutation [--all]"].join("|")}>`);
    return 2;
  }
  if (name === "mutation") return mutation(rest.length === 1);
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
