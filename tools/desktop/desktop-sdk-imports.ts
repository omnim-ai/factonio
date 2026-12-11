// AST half of the Desktop architecture gate (`bun run desktop:arch` runs it after dependency-cruiser).
//
// `@hermes/plugin-sdk` is an ambient `declare module`, so dependency-cruiser cannot tell its
// type-only imports from runtime ones. This check parses every src/desktop/ .ts / .tsx file
// (except .d.ts) with oxc-parser and fails closed (a file that does not parse is a parse-error):
//   - sdk-free-pure-core: src/desktop/pure/ production files reference the SDK in no form at all
//     (value, type-only, re-export, dynamic import(), require() or `import("…")` type).
//   - sdk-runtime-only-in-api: outside src/desktop/api/ the SDK may be imported as types only.
import { readdirSync, readFileSync } from "node:fs";
import { join } from "node:path";
import type {
  Argument, CallExpression, ExportNamedDeclaration, Expression, ImportDeclaration, Node, Program, TSImportEqualsDeclaration,
} from "oxc-parser";
import { lineOf, lineStarts, ParseError, parseModule, walk } from "./oxc-ast";

export const SDK = "@hermes/plugin-sdk";
const PURE_RE = /^src\/desktop\/pure\//;
const API_RE = /^src\/desktop\/api\//;
const TEST_RE = /\.test\.tsx?$/;
const SOURCE_RE = /\.tsx?$/;
const DECLARATION_RE = /\.d\.tsx?$/;

export type SdkUse = "value" | "type";

export interface Violation {
  readonly file: string;
  readonly line: number;
  readonly rule:
    | "sdk-free-pure-core"
    | "sdk-runtime-only-in-api"
    | "pure-test-seeded-fc"
    | "pure-test-no-math-random"
    | "no-legacy-nullish-fallback";
  readonly text: string;
}

function isSdk(node: Node | null | undefined): boolean {
  if (node?.type === "Literal") return node.value === SDK;
  if (node?.type !== "TemplateLiteral" || node.expressions.length > 0) return false;
  return node.quasis.length === 1 && node.quasis[0]?.value.cooked === SDK;
}

function importUse(node: ImportDeclaration): SdkUse {
  if (node.importKind === "type") return "type";
  // An empty `{}` clause keeps the module load (a side-effect import).
  if (node.specifiers.length === 0) return "value";
  return node.specifiers.some(s => s.type !== "ImportSpecifier" || s.importKind !== "type") ? "value" : "type";
}

function exportUse(node: ExportNamedDeclaration): SdkUse {
  if (node.exportKind === "type") return "type";
  return node.specifiers.length === 0 || node.specifiers.some(s => s.exportKind !== "type") ? "value" : "type";
}

function isRequireCall(node: CallExpression): boolean {
  return node.callee.type === "Identifier" && node.callee.name === "require" && isSdk(node.arguments[0]);
}

function importEqualsUse(node: TSImportEqualsDeclaration): SdkUse | undefined {
  const ref = node.moduleReference;
  if (ref.type !== "TSExternalModuleReference" || !isSdk(ref.expression)) return undefined;
  return node.importKind === "type" ? "type" : "value";
}

function moduleDeclarationUse(node: Node): SdkUse | undefined {
  if (node.type === "ImportDeclaration") return isSdk(node.source) ? importUse(node) : undefined;
  if (node.type === "ExportNamedDeclaration") return isSdk(node.source) ? exportUse(node) : undefined;
  if (node.type === "ExportAllDeclaration") return isSdk(node.source) ? (node.exportKind === "type" ? "type" : "value") : undefined;
  return node.type === "TSImportEqualsDeclaration" ? importEqualsUse(node) : undefined;
}

/** How `node` itself references the SDK, or undefined when it does not. */
export function sdkUse(node: Node): SdkUse | undefined {
  if (node.type === "ImportExpression") return isSdk(node.source) ? "value" : undefined;
  if (node.type === "CallExpression") return isRequireCall(node) ? "value" : undefined;
  if (node.type === "TSImportType") return isSdk(node.source) ? "type" : undefined;
  return moduleDeclarationUse(node);
}

function ruleFor(file: string, use: SdkUse): Violation["rule"] | undefined {
  if (PURE_RE.test(file) && !TEST_RE.test(file)) return "sdk-free-pure-core";
  if (use === "value" && !API_RE.test(file)) return "sdk-runtime-only-in-api";
  return undefined;
}

function isMemberCall(node: CallExpression, obj: string, prop: string): boolean {
  const callee = node.callee;
  return callee.type === "MemberExpression" && !callee.computed && callee.object.type === "Identifier"
    && callee.property.type === "Identifier" && callee.object.name === obj && callee.property.name === prop;
}

function unwrapExpr(node: Argument): Argument {
  let cur = node;
  while (cur.type === "ParenthesizedExpression" || cur.type === "TSAsExpression" || cur.type === "TSSatisfiesExpression") {
    cur = cur.expression;
  }
  return cur;
}

function objectHasNumericSeed(node: Argument): boolean {
  const expr = unwrapExpr(node);
  if (expr.type !== "ObjectExpression") return false;
  return expr.properties.some(p => {
    if (p.type !== "Property" || p.computed || p.shorthand || p.method || p.kind !== "init") return false;
    if (p.key.type !== "Identifier" || p.key.name !== "seed") return false;
    const value = unwrapExpr(p.value);
    return value.type === "Literal" && typeof value.value === "number";
  });
}

function collectSeededBindings(program: Program): ReadonlySet<string> {
  const seeded = new Set<string>();
  walk(program, node => {
    if (node.type === "VariableDeclarator" && node.id.type === "Identifier" && node.init !== null && objectHasNumericSeed(node.init)) {
      seeded.add(node.id.name);
    }
  });
  return seeded;
}

function callHasSeed(node: CallExpression, seededBindings: ReadonlySet<string>): boolean {
  const opts = node.arguments[1];
  if (opts === undefined) return false;
  const expr = unwrapExpr(opts);
  if (objectHasNumericSeed(expr)) return true;
  return expr.type === "Identifier" && seededBindings.has(expr.name);
}

function pureTestViolation(node: Node, seededBindings: ReadonlySet<string>): Violation["rule"] | undefined {
  if (node.type !== "CallExpression") return undefined;
  if (isMemberCall(node, "Math", "random")) return "pure-test-no-math-random";
  if (isMemberCall(node, "fc", "assert") && !callHasSeed(node, seededBindings)) return "pure-test-seeded-fc";
  return undefined;
}

const LEGACY_NULLISH_PAIRS: ReadonlyMap<string, string> = new Map([
  ["max_retries", "max_fix_rounds"],
  ["workstream", "tenant"],
  ["workstream_mode", "workstream_kind"],
]);

/** `o.name` / `o?.name` (one ChainExpression unwrapped) → `name`; anything else → undefined. */
function propName(node: Expression): string | undefined {
  const expr = node.type === "ChainExpression" ? node.expression : node;
  if (expr.type !== "MemberExpression" || expr.computed || expr.property.type !== "Identifier") return undefined;
  return expr.property.name;
}

function isLegacyNullishFallback(node: Node): boolean {
  if (node.type !== "LogicalExpression" || node.operator !== "??") return false;
  const left = propName(node.left);
  const right = propName(node.right);
  return left !== undefined && right !== undefined && LEGACY_NULLISH_PAIRS.get(left) === right;
}

/**
 * The child that TypeScript merges into `node`'s span: `typeof import(…)` is one ImportTypeNode and
 * `export import x = require(…)` one ImportEqualsDeclaration, so diagnostics start at the prefix.
 */
function prefixedChild(node: Node): Node | undefined {
  if (node.type === "TSTypeQuery") return node.exprName.type === "TSImportType" ? node.exprName : undefined;
  return node.type === "ExportNamedDeclaration" && node.declaration?.type === "TSImportEqualsDeclaration" ? node.declaration : undefined;
}

/** Violations in one src/desktop/ file; `file` is the repo-relative POSIX path. Throws when it does not parse. */
export function sdkViolations(file: string, text: string): Violation[] {
  const program = parseModule(file, text);
  const starts = lineStarts(text);
  const found: Violation[] = [];
  const checkPureTest = PURE_RE.test(file) && TEST_RE.test(file);
  const checkLegacyNullish = !TEST_RE.test(file);
  const seededBindings = checkPureTest ? collectSeededBindings(program) : new Set<string>();
  const merged = new Set<Node>();
  walk(program, node => {
    const child = prefixedChild(node);
    if (child !== undefined) merged.add(child);
    const use = merged.has(node) ? undefined : sdkUse(child ?? node);
    const rule = use !== undefined
      ? ruleFor(file, use)
      : (checkPureTest ? pureTestViolation(node, seededBindings) : (checkLegacyNullish && isLegacyNullishFallback(node) ? "no-legacy-nullish-fallback" : undefined));
    if (rule !== undefined) {
      found.push({ file, line: lineOf(starts, node.start), rule, text: text.slice(node.start, node.end).split("\n")[0] ?? "" });
    }
  });
  return found;
}

/** Repo-relative .ts / .tsx sources (no .d.ts) under `dir`, sorted. */
export function sourceFiles(root: string, dir: string): string[] {
  const entries = readdirSync(join(root, dir), { recursive: true, encoding: "utf8" });
  return entries
    .map(rel => `${dir}/${rel.split("\\").join("/")}`)
    .filter(rel => SOURCE_RE.test(rel) && !DECLARATION_RE.test(rel))
    .sort();
}

export function main(root: string): number {
  const files = sourceFiles(root, "src/desktop");
  if (files.length === 0) {
    console.error("desktop-sdk-imports: no src/desktop/ sources found");
    return 1;
  }
  const violations: Violation[] = [];
  let parseErrors = 0;
  for (const f of files) {
    try {
      violations.push(...sdkViolations(f, readFileSync(join(root, f), "utf8")));
    } catch (err) {
      if (!(err instanceof ParseError)) throw err;
      parseErrors += 1;
      console.error(`  error parse-error: ${err.file}:${err.line} ${err.detail}`);
    }
  }
  for (const v of violations) console.error(`  error ${v.rule}: ${v.file}:${v.line} ${v.text}`);
  const total = violations.length + parseErrors;
  const verdict = total === 0 ? "no violations" : `${total} violation(s)`;
  console.log(`desktop-sdk-imports: ${files.length} files checked, ${verdict}`);
  return total === 0 ? 0 : 1;
}

if (import.meta.main) process.exit(main(process.cwd()));
