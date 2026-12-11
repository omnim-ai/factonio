// Shared oxc-parser AST helpers for the Desktop AST gates (desktop-sdk-imports.ts, desktop-mirror-check.ts).
//
// Pure: parse one module (fail closed on any parser error), map UTF-16 offsets to 1-based lines with
// TypeScript's line-start rules, and walk the tree in source order.
import { parseSync, visitorKeys } from "oxc-parser";
import type { Node, Program } from "oxc-parser";

/** A parser error in `file` at 1-based `line`; the message is `<file>:<line>: <detail>`. */
export class ParseError extends Error {
  constructor(readonly file: string, readonly line: number, readonly detail: string) {
    super(`${file}:${line}: ${detail}`);
  }
}

/** Parse `text` as an ES module (`.tsx` → TSX, else TS); throws a ParseError on any parser error. */
export function parseModule(file: string, text: string): Program {
  const { program, errors } = parseSync(file, text, { lang: file.endsWith(".tsx") ? "tsx" : "ts", sourceType: "module" });
  const first = errors[0];
  if (first === undefined) return program;
  const offset = first.labels[0]?.start;
  const line = offset === undefined ? 1 : lineOf(lineStarts(text), offset);
  throw new ParseError(file, line, first.message);
}

/** UTF-16 offsets where each line starts: after `\r\n`, a lone `\r`, `\n`, U+2028 or U+2029. */
export function lineStarts(text: string): number[] {
  const starts = [0];
  for (const m of text.matchAll(/\r\n?|[\n\u2028\u2029]/g)) starts.push(m.index + m[0].length);
  return starts;
}

/** 1-based line holding UTF-16 `offset`, given `lineStarts(text)`. */
export function lineOf(starts: readonly number[], offset: number): number {
  let lo = 0;
  let hi = starts.length - 1;
  while (lo < hi) {
    const mid = (lo + hi + 1) >> 1;
    if ((starts[mid] ?? 0) <= offset) lo = mid;
    else hi = mid - 1;
  }
  return lo + 1;
}

function isNode(value: unknown): value is Node {
  return typeof value === "object" && value !== null && typeof (value as { type?: unknown }).type === "string";
}

function children(node: Node): Node[] {
  const fields = node as unknown as Readonly<Record<string, unknown>>;
  return (visitorKeys[node.type] ?? []).flatMap(key => {
    const value = fields[key];
    const items: readonly unknown[] = Array.isArray(value) ? (value as readonly unknown[]) : [value];
    return items.filter(isNode);
  });
}

/** Pre-order, source-order traversal of `node` and every descendant. */
export function walk(node: Node, visit: (node: Node) => void): void {
  visit(node);
  for (const child of children(node)) walk(child, visit);
}
