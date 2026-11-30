// Read-only Desktop verification runner: `bun scripts/desktop-gate.ts <gate>`.
//
// With a local `node_modules/` (dev, CI) the tool runs in the checkout. Without one (a tracked-only
// checkout such as the harness dogfood copy) `bun install --frozen-lockfile` is cached out of tree
// under os.tmpdir() keyed by sha256(bun.lock), the gate's inputs are staged into a temp dir whose
// `node_modules` links to that cache, and the staging dir is removed afterwards. Either way the
// checkout is never written.
import { createHash, randomBytes } from "node:crypto";
import { cpSync, existsSync, mkdirSync, mkdtempSync, readFileSync, renameSync, rmSync, symlinkSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";

const ROOT = resolve(dirname(import.meta.path), "..");

interface Gate {
  /** Executable under node_modules/.bin. */
  readonly bin: string;
  readonly args: readonly string[];
  /** Repo-relative files and directories the tool reads. */
  readonly inputs: readonly string[];
}

// lint / arch / test / health / mutation join this table with their config files.
export const GATES: Readonly<Record<string, Gate>> = {
  typecheck: {
    bin: "tsrs",
    args: ["--noEmit", "-p", "tsconfig.json"],
    inputs: ["package.json", "tsconfig.json", "desktop-src", "scripts"],
  },
};

const PLANNED = new Set(["lint", "arch", "test", "health", "mutation"]);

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

function runStaged(gate: Gate): number {
  const modules = cachedNodeModules();
  const stage = mkdtempSync(join(tmpdir(), "factonio-desktop-gate-"));
  try {
    for (const rel of gate.inputs) {
      const src = join(ROOT, rel);
      if (!existsSync(src)) throw new Error(`missing gate input: ${rel}`);
      cpSync(src, join(stage, rel), { recursive: true });
    }
    symlinkSync(modules, join(stage, "node_modules"), "dir");
    return run(join(modules, ".bin", gate.bin), gate.args, stage);
  } finally {
    rmSync(stage, { recursive: true, force: true });
  }
}

export function main(argv: readonly string[]): number {
  const [name, ...rest] = argv;
  if (name === undefined || rest.length > 0) {
    console.error(`usage: bun scripts/desktop-gate.ts <${Object.keys(GATES).join("|")}>`);
    return 2;
  }
  const gate = GATES[name];
  if (gate === undefined) {
    console.error(PLANNED.has(name)
      ? `desktop-gate: '${name}' is not wired yet; refusing to report a pass`
      : `desktop-gate: unknown gate '${name}'`);
    return 2;
  }
  const local = join(ROOT, "node_modules", ".bin", gate.bin);
  return existsSync(local) ? run(local, gate.args, ROOT) : runStaged(gate);
}

if (import.meta.main) {
  try {
    process.exit(main(Bun.argv.slice(2)));
  } catch (err) {
    console.error(`desktop-gate: ${err instanceof Error ? err.message : String(err)}`);
    process.exit(1);
  }
}
