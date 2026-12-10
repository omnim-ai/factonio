#!/usr/bin/env node
// Factonio o11y starter: stdlib-only span capture that serializes OTLP/JSON for the `otel_traces` Report Parser
// (Node ESM).
//
// Copy `OtlpCapture` next to the code you trace: create one capture per service, wrap each unit of work in
// `startSpan(...)` / `span.end()`, then `write(path)` the capture (one `ExportTraceServiceRequest`, compact JSON on
// one line). Spans use wall-clock nanoseconds and CSPRNG ids unique within the capture; only ended spans are
// exported, in start order. Attribute values map string -> stringValue, boolean -> boolValue, bigint or safe
// integer (64-bit) -> intValue and any other finite number -> doubleValue; anything else throws an `Error`. The
// demo document is byte-identical to the Python, JS, Go and Rust starters.
//
// Run the demo (from the repository root):
//   node .factonio/o11y/otlp_capture.mjs                                       # print it
//   node .factonio/o11y/otlp_capture.mjs --out build/factonio/o11y/spans.json  # write it (creates parent dirs)

import { mkdirSync, realpathSync, writeFileSync } from "node:fs";
import { dirname } from "node:path";
import { pathToFileURL } from "node:url";

const SCOPE_NAME = "factonio.otlp_capture";
const MIN_INT64 = -(2n ** 63n);
const MAX_INT64 = 2n ** 63n - 1n;
const MAX_ID_ATTEMPTS = 64;
const DEMO_SERVICE = "factonio-o11y-demo";
const DEMO_START_NS = 1700000000000000000n;

function quote(text) {
  let out = '"';
  for (let i = 0; i < text.length; i++) {
    const ch = text[i];
    const code = text.charCodeAt(i);
    if (ch === '"' || ch === "\\") out += "\\" + ch;
    else if (code >= 0x20 && code <= 0x7e) out += ch;
    else out += "\\u" + code.toString(16).padStart(4, "0");
  }
  return out + '"';
}

function anyValue(value) {
  if (typeof value === "boolean") return `{"boolValue":${value}}`;
  if (typeof value === "bigint" || Number.isSafeInteger(value)) {
    const big = BigInt(value);
    if (big < MIN_INT64 || big > MAX_INT64) throw new Error("int attribute values must fit in 64 bits");
    return `{"intValue":"${big}"}`;
  }
  if (typeof value === "number") {
    if (!Number.isFinite(value)) throw new Error("float attribute values must be finite");
    return `{"doubleValue":${JSON.stringify(value)}}`;
  }
  if (typeof value === "string") return `{"stringValue":${quote(value)}}`;
  throw new Error(`unsupported attribute value type ${typeof value}`);
}

const hex = (bytes) => Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join("");

function wallClockNs() {
  const origin = BigInt(Date.now()) * 1000000n;
  const hr0 = process.hrtime.bigint();
  return () => origin + (process.hrtime.bigint() - hr0);
}

export class Span {
  constructor(capture, traceId, spanId, parentId, name, startNs) {
    Object.assign(this, { capture, traceId, spanId, parentId, name, startNs, endNs: null, error: false });
    this.attributes = new Map();
  }

  setAttributes(attributes) {
    if (attributes === null || typeof attributes !== "object" || Array.isArray(attributes)) {
      throw new Error("attributes must be a plain object");
    }
    const encoded = Object.entries(attributes).map(([key, value]) => {
      if (key === "") throw new Error("attribute keys must be non-empty strings");
      return [key, anyValue(value)];
    });
    for (const [key, value] of encoded) this.attributes.set(key, value);
    return this;
  }

  end(error = false) {
    if (this.endNs !== null) throw new Error(`span ${JSON.stringify(this.name)} already ended`);
    const now = this.capture.clock();
    this.endNs = now > this.startNs ? now : this.startNs;
    this.error = Boolean(error);
  }

  toOtlpJson() {
    const parent = this.parentId ? `,"parentSpanId":"${hex(this.parentId)}"` : "";
    const keys = [...this.attributes.keys()].sort((a, b) => (a < b ? -1 : a > b ? 1 : 0));
    const attrs = keys.map((k) => `{"key":${quote(k)},"value":${this.attributes.get(k)}}`).join(",");
    return `{"traceId":"${hex(this.traceId)}","spanId":"${hex(this.spanId)}"${parent},` +
      `"name":${quote(this.name)},"startTimeUnixNano":"${this.startNs}","endTimeUnixNano":"${this.endNs}",` +
      `"attributes":[${attrs}],"status":{"code":${this.error ? 2 : 0}}}`;
  }
}

export class OtlpCapture {
  // `clock()` returns Unix nanoseconds as a bigint; `newId(n)` returns `n` random bytes.
  constructor(serviceName, { clock = wallClockNs(), newId = (n) => globalThis.crypto.getRandomValues(new Uint8Array(n)) } = {}) {
    if (typeof serviceName !== "string" || serviceName === "") throw new Error("serviceName must be a non-empty string");
    Object.assign(this, { serviceName, clock, newId, spans: [], ids: new Set() });
  }

  freshId(size) {
    for (let i = 0; i < MAX_ID_ATTEMPTS; i++) {
      const raw = Uint8Array.from(this.newId(size));
      const key = hex(raw);
      if (raw.length === size && raw.some((b) => b !== 0) && !this.ids.has(key)) {
        this.ids.add(key);
        return raw;
      }
    }
    throw new Error(`could not draw a fresh ${size}-byte id`);
  }

  startSpan(name, attributes = {}, parent = null) {
    if (typeof name !== "string" || name === "") throw new Error("span name must be a non-empty string");
    if (parent !== null && (!(parent instanceof Span) || parent.capture !== this)) {
      throw new Error("parent must be a span of this capture");
    }
    const traceId = parent ? parent.traceId : this.freshId(16);
    const span = new Span(this, traceId, this.freshId(8), parent ? parent.spanId : null, name, this.clock());
    span.setAttributes(attributes ?? {});
    this.spans.push(span);
    return span;
  }

  toOtlpJson() {
    const spans = this.spans.filter((s) => s.endNs !== null).map((s) => s.toOtlpJson()).join(",");
    return '{"resourceSpans":[{"resource":{"attributes":[{"key":"service.name","value":{"stringValue":' +
      `${quote(this.serviceName)}}}]},"scopeSpans":[{"scope":{"name":"${SCOPE_NAME}"},"spans":[${spans}]}]}]}\n`;
  }

  write(path) {
    mkdirSync(dirname(path), { recursive: true });
    writeFileSync(path, this.toOtlpJson(), "utf8");
  }
}

export function demoCapture() {
  const ticks = [0n, 1n, 3n, 5n].map((ms) => DEMO_START_NS + ms * 1000000n);
  const counters = new Map();
  const nextId = (size) => {
    const n = (counters.get(size) ?? 0) + 1;
    counters.set(size, n);
    const out = new Uint8Array(size);
    out[size - 1] = n;
    return out;
  };
  const capture = new OtlpCapture(DEMO_SERVICE, { clock: () => ticks.shift(), newId: nextId });
  const root = capture.startSpan("GET /smoke", { "http.route": "/smoke" });
  const child = capture.startSpan("render", {}, root);
  child.end();
  root.end();
  return capture;
}

function main(argv) {
  if (argv.length === 0) {
    process.stdout.write(demoCapture().toOtlpJson());
    return 0;
  }
  if (argv.length === 2 && argv[0] === "--out" && argv[1] !== "") {
    demoCapture().write(argv[1]);
    return 0;
  }
  process.stderr.write("usage: otlp_capture.mjs [--out <path>]\n");
  return 2;
}

if (process.argv[1] && import.meta.url === pathToFileURL(realpathSync(process.argv[1])).href) {
  process.exitCode = main(process.argv.slice(2));
}
