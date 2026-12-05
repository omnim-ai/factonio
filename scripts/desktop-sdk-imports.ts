// AST half of the Desktop architecture gate (`bun run desktop:arch` runs it after dependency-cruiser).
//
// `@hermes/plugin-sdk` is an ambient `declare module`, so dependency-cruiser cannot tell its
// type-only imports from runtime ones. This check parses every src/desktop/ .ts / .tsx file
// (except .d.ts) with the TypeScript compiler API and fails closed:
//   - sdk-free-pure-core: src/desktop/pure/ production files reference the SDK in no form at all
//     (value, type-only, re-export, dynamic import(), require() or `import("…")` type).
//   - sdk-runtime-only-in-api: outside src/desktop/api/ the SDK may be imported as types only.
import { readdirSync, readFileSync } from "node:fs";
import { join } from "node:path";
import ts from "typescript";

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

function isSdk(node: ts.Node | undefined): boolean {
  return node !== undefined && ts.isStringLiteralLike(node) && node.text === SDK;
}

function namedUse(elements: ts.NodeArray<ts.ImportSpecifier | ts.ExportSpecifier>): SdkUse {
  // An empty `{}` clause keeps the module load (a side-effect import).
  return elements.length === 0 || elements.some(e => !e.isTypeOnly) ? "value" : "type";
}

function importUse(node: ts.ImportDeclaration): SdkUse {
  const clause = node.importClause;
  if (clause === undefined) return "value";
  if (clause.isTypeOnly) return "type";
  if (clause.name !== undefined) return "value";
  const bindings = clause.namedBindings;
  if (bindings === undefined || ts.isNamespaceImport(bindings)) return "value";
  return namedUse(bindings.elements);
}

function exportUse(node: ts.ExportDeclaration): SdkUse {
  if (node.isTypeOnly) return "type";
  const clause = node.exportClause;
  if (clause === undefined || ts.isNamespaceExport(clause)) return "value";
  return namedUse(clause.elements);
}

function isLoaderCall(node: ts.CallExpression): boolean {
  const callee = node.expression;
  return callee.kind === ts.SyntaxKind.ImportKeyword || (ts.isIdentifier(callee) && callee.text === "require");
}

function isSdkImportType(node: ts.ImportTypeNode): boolean {
  return ts.isLiteralTypeNode(node.argument) && isSdk(node.argument.literal);
}

function importEqualsUse(node: ts.ImportEqualsDeclaration): SdkUse | undefined {
  const ref = node.moduleReference;
  if (!ts.isExternalModuleReference(ref) || !isSdk(ref.expression)) return undefined;
  return node.isTypeOnly ? "type" : "value";
}

function moduleDeclarationUse(node: ts.Node): SdkUse | undefined {
  if (ts.isImportDeclaration(node)) return isSdk(node.moduleSpecifier) ? importUse(node) : undefined;
  if (ts.isExportDeclaration(node)) return isSdk(node.moduleSpecifier) ? exportUse(node) : undefined;
  if (ts.isImportEqualsDeclaration(node)) return importEqualsUse(node);
  return undefined;
}

/** How `node` itself references the SDK, or undefined when it does not. */
export function sdkUse(node: ts.Node): SdkUse | undefined {
  if (ts.isCallExpression(node)) return isLoaderCall(node) && isSdk(node.arguments[0]) ? "value" : undefined;
  if (ts.isImportTypeNode(node)) return isSdkImportType(node) ? "type" : undefined;
  return moduleDeclarationUse(node);
}

function ruleFor(file: string, use: SdkUse): Violation["rule"] | undefined {
  if (PURE_RE.test(file) && !TEST_RE.test(file)) return "sdk-free-pure-core";
  if (use === "value" && !API_RE.test(file)) return "sdk-runtime-only-in-api";
  return undefined;
}

function scriptKind(file: string): ts.ScriptKind {
  return file.endsWith(".tsx") ? ts.ScriptKind.TSX : ts.ScriptKind.TS;
}

function isMemberCall(node: ts.CallExpression, obj: string, prop: string): boolean {
  const expr = node.expression;
  return ts.isPropertyAccessExpression(expr) && ts.isIdentifier(expr.expression)
    && expr.expression.text === obj && expr.name.text === prop;
}

function unwrapExpr(node: ts.Expression): ts.Expression {
  let cur = node;
  while (ts.isAsExpression(cur) || ts.isSatisfiesExpression(cur) || ts.isParenthesizedExpression(cur)) {
    cur = cur.expression;
  }
  return cur;
}

function objectHasNumericSeed(node: ts.Expression): boolean {
  const expr = unwrapExpr(node);
  if (!ts.isObjectLiteralExpression(expr)) return false;
  return expr.properties.some(
    p => ts.isPropertyAssignment(p) && ts.isIdentifier(p.name) && p.name.text === "seed"
      && ts.isNumericLiteral(unwrapExpr(p.initializer)),
  );
}

function collectSeededBindings(source: ts.SourceFile): ReadonlySet<string> {
  const seeded = new Set<string>();
  const walk = (node: ts.Node): void => {
    if (ts.isVariableDeclaration(node) && ts.isIdentifier(node.name) && node.initializer !== undefined) {
      if (objectHasNumericSeed(node.initializer)) seeded.add(node.name.text);
    }
    ts.forEachChild(node, walk);
  };
  walk(source);
  return seeded;
}

function callHasSeed(node: ts.CallExpression, seededBindings: ReadonlySet<string>): boolean {
  const opts = node.arguments[1];
  if (opts === undefined) return false;
  const expr = unwrapExpr(opts);
  if (objectHasNumericSeed(expr)) return true;
  return ts.isIdentifier(expr) && seededBindings.has(expr.text);
}

function pureTestViolation(node: ts.Node, seededBindings: ReadonlySet<string>): Violation["rule"] | undefined {
  if (!ts.isCallExpression(node)) return undefined;
  if (isMemberCall(node, "Math", "random")) return "pure-test-no-math-random";
  if (isMemberCall(node, "fc", "assert") && !callHasSeed(node, seededBindings)) return "pure-test-seeded-fc";
  return undefined;
}

const LEGACY_NULLISH_PAIRS: ReadonlyMap<string, string> = new Map([
  ["max_retries", "max_fix_rounds"],
  ["workstream", "tenant"],
  ["workstream_mode", "workstream_kind"],
]);

function propName(node: ts.Expression): string | undefined {
  return ts.isPropertyAccessExpression(node) ? node.name.text : undefined;
}

function isLegacyNullishFallback(node: ts.Node): boolean {
  if (!ts.isBinaryExpression(node) || node.operatorToken.kind !== ts.SyntaxKind.QuestionQuestionToken) return false;
  const left = propName(node.left);
  const right = propName(node.right);
  return left !== undefined && right !== undefined && LEGACY_NULLISH_PAIRS.get(left) === right;
}

/** Violations in one src/desktop/ file; `file` is the repo-relative POSIX path. */
export function sdkViolations(file: string, text: string): Violation[] {
  const source = ts.createSourceFile(file, text, ts.ScriptTarget.Latest, true, scriptKind(file));
  const found: Violation[] = [];
  const checkPureTest = PURE_RE.test(file) && TEST_RE.test(file);
  const checkLegacyNullish = !TEST_RE.test(file);
  const seededBindings = checkPureTest ? collectSeededBindings(source) : new Set<string>();
  const visit = (node: ts.Node): void => {
    const use = sdkUse(node);
    const rule = use !== undefined
      ? ruleFor(file, use)
      : (checkPureTest ? pureTestViolation(node, seededBindings) : (checkLegacyNullish && isLegacyNullishFallback(node) ? "no-legacy-nullish-fallback" : undefined));
    if (rule !== undefined) {
      const line = source.getLineAndCharacterOfPosition(node.getStart(source)).line + 1;
      found.push({ file, line, rule, text: node.getText(source).split("\n")[0] ?? "" });
    }
    ts.forEachChild(node, visit);
  };
  visit(source);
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
  const violations = files.flatMap(f => sdkViolations(f, readFileSync(join(root, f), "utf8")));
  for (const v of violations) console.error(`  error ${v.rule}: ${v.file}:${v.line} ${v.text}`);
  const verdict = violations.length === 0 ? "no violations" : `${violations.length} violation(s)`;
  console.log(`desktop-sdk-imports: ${files.length} files checked, ${verdict}`);
  return violations.length === 0 ? 0 : 1;
}

if (import.meta.main) process.exit(main(process.cwd()));
