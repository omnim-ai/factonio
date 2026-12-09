// No-Mirror half of the Desktop architecture gate (`bun run desktop:arch` runs it last).
//
// The backend (`src/factonio/` + `dashboard/` projections) is the only domain core; src/desktop/ is a
// thin presentation adapter. This check fails closed against a shrink-only baseline
// (.factonio/frontend_mirror_baseline.json):
//   - mirror-marker: comments/code announcing a client-side mirror of backend logic (line regex).
//   - display-string-gate: a status badge display string used as a comparison operand, a
//     `.has(` / `.includes(` argument, a `new Set([...])` member or a `case` label. Found on the
//     TypeScript AST, so brackets, generics, comments and line breaks cannot hide a badge.
//   - max_pure_loc: production LOC of src/desktop/pure/*.ts must equal the baseline exactly, so the
//     budget can only shrink.
// Live hits above an entry, unlisted hits, stale or zero entries, a LOC mismatch and a missing or
// schema-invalid baseline all fail. Key order and whitespace are free, so a hand edit re-serialized with
// `json.dumps(indent=2, sort_keys=True)` still gets the exact semantic diagnostic.
import { readdirSync, readFileSync } from "node:fs";
import { join } from "node:path";
import ts from "typescript";

export const BASELINE_PATH = ".factonio/frontend_mirror_baseline.json";
export const RULES = ["display-string-gate", "mirror-marker"] as const;
export type RuleId = (typeof RULES)[number];

const MIRROR_MARKER_RE =
  /\bclient(?:[- ]side)?\s+mirror|\bdesktop\s+twin\b|\bmirror(?:s|ed|ing)?\s+(?:of\s+)?(?:the\s+)?(?:backend\b|`?[\w./-]+\.py\b|`[a-z_]\w*\.[a-z_][\w.]*`)|\bpython\s+parity\b|\bFraction\(str\b/i;
const BADGES: ReadonlySet<string> = new Set(["Rejected", "Inconclusive", "Needs you", "Ready"]);
const EQUALITY_OPS: ReadonlySet<ts.SyntaxKind> = new Set([
  ts.SyntaxKind.EqualsEqualsEqualsToken, ts.SyntaxKind.ExclamationEqualsEqualsToken,
  ts.SyntaxKind.EqualsEqualsToken, ts.SyntaxKind.ExclamationEqualsToken,
]);
const MEMBERSHIP_METHODS: ReadonlySet<string> = new Set(["has", "includes"]);

const SOURCE_RE = /\.tsx?$/;
const TEST_RE = /\.test\.tsx?$/;
const TEST_DIR_PREFIX = "src/desktop/test/";
const PURE_FILE_RE = /^src\/desktop\/pure\/[^/]+\.ts$/;
const BASELINE_KEY_RE = /^src\/desktop\/(?:[\w-][\w.-]*\/)*[\w-][\w.-]*\.tsx?$/;

export interface Hit {
  readonly rule: RuleId;
  readonly line: number;
  readonly text: string;
}

export interface Baseline {
  readonly schema_version: 1;
  readonly max_pure_loc: number;
  readonly violations: Readonly<Record<string, Readonly<Partial<Record<RuleId, number>>>>>;
}

export interface Failure {
  readonly kind: string;
  readonly detail: string;
}

type Wrapper = ts.ParenthesizedExpression | ts.AsExpression | ts.SatisfiesExpression | ts.NonNullExpression;

function isWrapper(node: ts.Node): node is Wrapper {
  return ts.isParenthesizedExpression(node) || ts.isAsExpression(node) || ts.isSatisfiesExpression(node) || ts.isNonNullExpression(node);
}

/** The expression under any parentheses, `as`, `satisfies` and `!` wrappers. */
function unwrapExpr(node: ts.Node): ts.Node {
  let n = node;
  while (isWrapper(n)) n = n.expression;
  return n;
}

/** The badge literal node under `node`'s wrappers, or null; hits are attributed to its own line. */
function badgeLiteral(node: ts.Node): ts.Node | null {
  const n = unwrapExpr(node);
  return (ts.isStringLiteral(n) || ts.isNoSubstitutionTemplateLiteral(n)) && BADGES.has(n.text) ? n : null;
}

function membershipArgs(node: ts.CallExpression): readonly ts.Node[] {
  const callee = node.expression;
  return ts.isPropertyAccessExpression(callee) && MEMBERSHIP_METHODS.has(callee.name.text) ? node.arguments : [];
}

function setLiteralMembers(node: ts.NewExpression): readonly ts.Node[] {
  const arg = node.arguments?.[0];
  const first = arg === undefined ? undefined : unwrapExpr(arg);
  const isSet = ts.isIdentifier(node.expression) && node.expression.text === "Set";
  return isSet && first !== undefined && ts.isArrayLiteralExpression(first) ? first.elements : [];
}

/** Nodes in a gating position: equality operands, has/includes args, `new Set([...])` members, case labels. */
function gatingOperands(node: ts.Node): readonly ts.Node[] {
  if (ts.isBinaryExpression(node)) return EQUALITY_OPS.has(node.operatorToken.kind) ? [node.left, node.right] : [];
  if (ts.isCallExpression(node)) return membershipArgs(node);
  if (ts.isNewExpression(node)) return setLiteralMembers(node);
  return ts.isCaseClause(node) ? [node.expression] : [];
}

/** 1-based lines holding a badge literal in a gating position, from the TypeScript AST. */
function displayGateLines(source: ts.SourceFile): Set<number> {
  const lines = new Set<number>();
  const visit = (node: ts.Node): void => {
    for (const operand of gatingOperands(node)) {
      const literal = badgeLiteral(operand);
      if (literal !== null) lines.add(source.getLineAndCharacterOfPosition(literal.getStart(source)).line + 1);
    }
    ts.forEachChild(node, visit);
  };
  visit(source);
  return lines;
}

const LINE_TERMINATOR_RE = /(?:\r\n|[\r\n\u2028\u2029])$/;

/** Source lines split at TypeScript's own line starts (LF, CRLF, CR, U+2028, U+2029), terminators stripped. */
function sourceLines(source: ts.SourceFile): string[] {
  const starts = source.getLineStarts();
  const text = source.text;
  return starts.map((start, i) => text.slice(start, starts[i + 1] ?? text.length).replace(LINE_TERMINATOR_RE, ""));
}

/** Every rule hit in one source text (`file` picks TS vs TSX parsing); a line counts at most once per rule. */
export function scanSource(text: string, file = "source.ts"): Hit[] {
  const kind = file.endsWith(".tsx") ? ts.ScriptKind.TSX : ts.ScriptKind.TS;
  const source = ts.createSourceFile(file, text, ts.ScriptTarget.Latest, true, kind);
  const gateLines = displayGateLines(source);
  const hits: Hit[] = [];
  for (const [i, raw] of sourceLines(source).entries()) {
    const line = i + 1;
    if (MIRROR_MARKER_RE.test(raw)) hits.push({ rule: "mirror-marker", line, text: raw.trim() });
    if (gateLines.has(line)) hits.push({ rule: "display-string-gate", line, text: raw.trim() });
  }
  return hits;
}

/** True for repo-relative paths the scan covers: src/desktop/ .ts/.tsx, never tests. */
export function isScanned(rel: string): boolean {
  return rel.startsWith("src/desktop/") && SOURCE_RE.test(rel) && !TEST_RE.test(rel) && !rel.startsWith(TEST_DIR_PREFIX);
}

/** True for production src/desktop/pure/*.ts files (non-recursive) counted by max_pure_loc. */
export function isPureLocFile(rel: string): boolean {
  return PURE_FILE_RE.test(rel) && !TEST_RE.test(rel);
}

/** `wc -l` of one text: newline count, plus 1 for a non-empty unterminated last line. */
export function pureLoc(text: string): number {
  let n = 0;
  for (const ch of text) if (ch === "\n") n += 1;
  return text !== "" && !text.endsWith("\n") ? n + 1 : n;
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

function isRuleId(key: string): key is RuleId {
  return (RULES as readonly string[]).includes(key);
}

function parseCounts(file: string, value: unknown): Partial<Record<RuleId, number>> {
  if (!isRecord(value) || Object.keys(value).length === 0) throw new Error(`violations[${JSON.stringify(file)}] must be a non-empty object`);
  const counts: Partial<Record<RuleId, number>> = {};
  for (const [rule, count] of Object.entries(value)) {
    if (!isRuleId(rule)) throw new Error(`violations[${JSON.stringify(file)}] has unknown rule id ${JSON.stringify(rule)}`);
    if (typeof count !== "number" || !Number.isSafeInteger(count) || count < 1) {
      throw new Error(`violations[${JSON.stringify(file)}][${rule}] must be a positive integer`);
    }
    counts[rule] = count;
  }
  return counts;
}

function parseViolations(value: unknown): Record<string, Partial<Record<RuleId, number>>> {
  if (!isRecord(value)) throw new Error("violations must be an object");
  const out: Record<string, Partial<Record<RuleId, number>>> = {};
  for (const [file, counts] of Object.entries(value)) {
    if (!BASELINE_KEY_RE.test(file) || !isScanned(file)) throw new Error(`violations key is not a scanned src/desktop/ path: ${JSON.stringify(file)}`);
    out[file] = parseCounts(file, counts);
  }
  return out;
}

/** Baseline text as `json.dumps(baseline, indent=2, sort_keys=True) + "\n"`: sorted keys at every level. */
export function formatBaseline(baseline: Baseline): string {
  const violations: Record<string, Partial<Record<RuleId, number>>> = {};
  for (const file of Object.keys(baseline.violations).sort()) {
    const counts = baseline.violations[file] ?? {};
    violations[file] = Object.fromEntries(Object.entries(counts).sort(([a], [b]) => (a < b ? -1 : 1)));
  }
  return `${JSON.stringify({ max_pure_loc: baseline.max_pure_loc, schema_version: baseline.schema_version, violations }, null, 2)}\n`;
}

const JSON_TOKEN_RE = /"(?:[^"\\]|\\.)*"|[{}[\]:]/g;

/** First key repeated within one object of syntactically valid JSON text, if any (JSON.parse keeps the last). */
function duplicateKey(raw: string): string | undefined {
  const tokens = raw.match(JSON_TOKEN_RE) ?? [];
  const stack: Array<Set<string>> = [];
  for (const [i, tok] of tokens.entries()) {
    if (tok === "{" || tok === "[") stack.push(new Set());
    else if (tok === "}" || tok === "]") stack.pop();
    else if (tokens[i + 1] === ":") {
      const keys = stack.at(-1) ?? new Set();
      const key = JSON.parse(tok) as string;
      if (keys.has(key)) return key;
      keys.add(key);
    }
  }
  return undefined;
}

/** Parse the baseline text; malformed JSON, duplicate keys or anything but the exact schema throws. */
export function parseBaseline(raw: string): Baseline {
  let data: unknown;
  try {
    data = JSON.parse(raw);
  } catch {
    throw new Error("baseline is not valid JSON");
  }
  if (!isRecord(data)) throw new Error("baseline must be a JSON object");
  const dup = duplicateKey(raw);
  if (dup !== undefined) throw new Error(`baseline has duplicate key ${JSON.stringify(dup)}`);
  const keys = Object.keys(data).sort().join(",");
  if (keys !== "max_pure_loc,schema_version,violations") throw new Error(`baseline keys must be exactly schema_version, max_pure_loc, violations (got ${keys || "none"})`);
  if (data["schema_version"] !== 1) throw new Error("schema_version must be 1");
  const max = data["max_pure_loc"];
  if (typeof max !== "number" || !Number.isSafeInteger(max) || max < 0) throw new Error("max_pure_loc must be a non-negative integer");
  return { schema_version: 1, max_pure_loc: max, violations: parseViolations(data["violations"]) };
}

function ruleFailures(file: string, rule: RuleId, hits: readonly Hit[], allowed: number | undefined): Failure[] {
  const live = hits.filter(h => h.rule === rule);
  if (allowed !== undefined && live.length < allowed) {
    return [{ kind: "stale-baseline", detail: `${file} ${rule}: baseline ${allowed} > live ${live.length}; shrink the entry` }];
  }
  if (live.length === 0 || live.length === allowed) return [];
  const why = allowed === undefined ? "not in baseline" : `${live.length} hits > baseline ${allowed}`;
  return live.map(h => ({ kind: rule, detail: `${file}:${h.line} ${h.text} (${why})` }));
}

function locFailures(live: number, max: number): Failure[] {
  if (live > max) return [{ kind: "pure-loc-budget", detail: `live ${live} > max ${max}` }];
  if (live < max) return [{ kind: "pure-loc-budget", detail: `stale max_pure_loc: live ${live} < max ${max}; lower the baseline` }];
  return [];
}

/** Verdict over live hits per scanned file, the live pure LOC total and the baseline: every failure. */
export function evaluate(live: ReadonlyMap<string, readonly Hit[]>, livePureLoc: number, baseline: Baseline): Failure[] {
  const failures: Failure[] = [];
  for (const [file, counts] of Object.entries(baseline.violations)) {
    if (!live.has(file)) failures.push({ kind: "stale-baseline", detail: `${file}: not a scanned file; remove the entry` });
    for (const [rule, count] of Object.entries(counts)) {
      if (count < 1) failures.push({ kind: "stale-baseline", detail: `${file} ${rule}: count ${count} must be positive; remove it` });
    }
  }
  for (const [file, hits] of live) {
    const allowed = baseline.violations[file];
    for (const rule of RULES) failures.push(...ruleFailures(file, rule, hits, allowed?.[rule]));
  }
  return [...failures, ...locFailures(livePureLoc, baseline.max_pure_loc)];
}

/** Repo-relative scanned files under src/desktop/, sorted. */
export function scannedFiles(root: string): string[] {
  const entries = readdirSync(join(root, "src/desktop"), { recursive: true, encoding: "utf8" });
  return entries.map(rel => `src/desktop/${rel.split("\\").join("/")}`).filter(isScanned).sort();
}

function check(root: string): { files: number; failures: Failure[] } {
  const files = scannedFiles(root);
  if (files.length === 0) return { files: 0, failures: [{ kind: "scan", detail: "no src/desktop/ sources found" }] };
  const live = new Map<string, Hit[]>();
  let loc = 0;
  for (const file of files) {
    const text = readFileSync(join(root, file), "utf8");
    live.set(file, scanSource(text, file));
    if (isPureLocFile(file)) loc += pureLoc(text);
  }
  let baseline: Baseline;
  try {
    baseline = parseBaseline(readFileSync(join(root, BASELINE_PATH), "utf8"));
  } catch (err) {
    return { files: files.length, failures: [{ kind: "baseline", detail: `${BASELINE_PATH}: ${err instanceof Error ? err.message : String(err)}` }] };
  }
  return { files: files.length, failures: evaluate(live, loc, baseline) };
}

export function main(root: string): number {
  let result: { files: number; failures: Failure[] };
  try {
    result = check(root);
  } catch (err) {
    result = { files: 0, failures: [{ kind: "scan", detail: err instanceof Error ? err.message : String(err) }] };
  }
  for (const f of result.failures) console.error(`  error ${f.kind}: ${f.detail}`);
  const verdict = result.failures.length === 0 ? "no violations" : `${result.failures.length} failure(s)`;
  console.log(`desktop-mirror-check: ${result.files} files checked, ${verdict}`);
  return result.failures.length === 0 ? 0 : 1;
}

if (import.meta.main) process.exit(main(process.cwd()));
