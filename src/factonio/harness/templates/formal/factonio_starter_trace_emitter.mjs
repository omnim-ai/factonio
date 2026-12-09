#!/usr/bin/env node
// Factonio formal starter: stdlib-only JSONL boundary-trace emitter for the `factonio_starter` model (Node ESM).
//
// Copy `TraceEmitter` next to the code you model and call `emit` right after each boundary action, passing a
// snapshot of the model's `state_vars`. Every record is one compact, sorted-key JSON line (`args` omitted when
// empty, no `ts`), byte-identical to the Python, JS, Go and Rust starters. Invalid input throws an `Error` and
// writes nothing.
//
// Run the demo and replay it against the model (from the repository root):
//   node .factonio/formal/factonio_starter_trace_emitter.mjs > .factonio/formal/factonio_starter_demo.jsonl
//   hermes factonio harness verify-trace . --config .factonio/formal/factonio_starter_trace.json \
//     --trace .factonio/formal/factonio_starter_demo.jsonl

import { realpathSync } from "node:fs";
import { pathToFileURL } from "node:url";

const IDENT_RE = /^[A-Za-z_][A-Za-z0-9_]{0,63}$/;
const TRACE_ID_RE = /^[A-Za-z0-9_][A-Za-z0-9_.:-]{0,127}$/;
const QUINT_RESERVED = new Set([
  "module", "import", "export", "from", "as", "const", "var", "val", "def", "pure", "action", "run", "temporal", "nondet",
  "assume", "type", "if", "else", "and", "or", "not", "all", "any", "implies", "iff", "true", "false",
  "match", "Set", "List", "Map", "Bool", "Int", "Nat", "Rec", "Tup", "str", "int", "bool",
]);
const MAX_SAFE_INT = Number.MAX_SAFE_INTEGER;
const MAX_LINE_BYTES = 65536;
const MAX_RECORDS = 2000;

/** @param {unknown} value @returns {boolean} an ASCII identifier that is no Quint reserved word */
function isIdent(value) {
  return typeof value === "string" && IDENT_RE.test(value) && !QUINT_RESERVED.has(value);
}

/** @param {unknown} value @param {string} label @returns {string} the canonical JSON of one scalar */
function scalarJson(value, label) {
  if (typeof value === "boolean") return value ? "true" : "false";
  if (typeof value === "number") {
    if (!Number.isInteger(value) || Math.abs(value) > MAX_SAFE_INT) {
      throw new Error(`${label}: numbers must be integers within +/-(2^53-1)`);
    }
    return String(value);
  }
  if (typeof value === "string") {
    for (const ch of value) {
      const code = ch.codePointAt(0) ?? 0;
      if (code < 0x20 || code > 0x7e || ch === '"' || ch === "\\") {
        throw new Error(`${label}: strings must be printable ASCII without '"' or '\\'`);
      }
    }
    return `"${value}"`;
  }
  throw new Error(`${label}: unsupported value type ${value === null ? "null" : typeof value}`);
}

/** @param {unknown} value @param {string} label @returns {string} */
function valueJson(value, label) {
  if (!Array.isArray(value)) return scalarJson(value, label);
  const kinds = new Set();
  const items = [];
  const length = value.length;
  for (let idx = 0; idx < length; idx += 1) {
    const desc = Reflect.getOwnPropertyDescriptor(value, String(idx));
    if (!desc) throw new Error(`${label}[${idx}]: sparse array holes are not allowed`);
    if (!desc.enumerable || !("value" in desc)) {
      throw new Error(`${label}[${idx}]: only enumerable data elements are allowed`);
    }
    const item = desc.value;
    kinds.add(typeof item);
    items.push(scalarJson(item, `${label}[${idx}]`));
  }
  if (kinds.size > 1) throw new Error(`${label}: list items must share one type`);
  return `[${items.join(",")}]`;
}

/** @param {unknown} fields @param {string} label @returns {string[]} sorted `"key":value` members */
function fieldMembers(fields, label) {
  const proto = fields === null || typeof fields !== "object" ? undefined : Object.getPrototypeOf(fields);
  if (proto !== Object.prototype && proto !== null) {
    throw new Error(`${label} must be a plain object`);
  }
  const record = /** @type {object} */ (fields);
  const values = new Map();
  for (const key of Reflect.ownKeys(record)) {
    if (typeof key !== "string") throw new Error(`${label}: symbol keys are not allowed`);
    if (!isIdent(key)) throw new Error(`${label}: key ${JSON.stringify(key)} is not an identifier`);
    const desc = Reflect.getOwnPropertyDescriptor(record, key);
    if (!desc || !desc.enumerable || !("value" in desc)) {
      throw new Error(`${label}.${key}: only enumerable data properties are allowed`);
    }
    values.set(key, desc.value);
  }
  return [...values.keys()].sort().map((key) => `"${key}":${valueJson(values.get(key), `${label}.${key}`)}`);
}

/** Writes schema-v1 trace records; `seq` counts from 1 per `trace_id`, whose first event must be `init`. */
export class TraceEmitter {
  /** @param {{write(chunk: string): unknown}} out */
  constructor(out) {
    this.out = out;
    /** @type {Map<string, number>} */
    this.seqs = new Map();
    this.records = 0;
  }

  /**
   * @param {string} traceId @param {string} event
   * @param {Record<string, unknown>} state @param {Record<string, unknown>} [args]
   */
  emit(traceId, event, state, args = {}) {
    if (this.records >= MAX_RECORDS) throw new Error(`more than ${MAX_RECORDS} records`);
    if (typeof traceId !== "string" || !TRACE_ID_RE.test(traceId)) {
      throw new Error(`trace_id ${JSON.stringify(traceId)} is not allowed`);
    }
    if (!isIdent(event)) {
      throw new Error(`event ${JSON.stringify(event)} is not an identifier`);
    }
    const seq = (this.seqs.get(traceId) ?? 0) + 1;
    const stateMembers = fieldMembers(state, "state");
    const argMembers = fieldMembers(args, "args");
    if (seq === 1 && event !== "init") throw new Error(`trace ${traceId} must start with init`);
    if (event === "init" && argMembers.length) throw new Error("init takes no args");
    const head = argMembers.length ? `"args":{${argMembers.join(",")}},` : "";
    const line = `{${head}"event":"${event}","seq":${seq},"state":{${stateMembers.join(",")}},` +
      `"trace_id":"${traceId}"}`;
    if (Buffer.byteLength(line, "utf8") > MAX_LINE_BYTES) throw new Error(`record exceeds ${MAX_LINE_BYTES} bytes`);
    this.out.write(`${line}\n`);
    this.seqs.set(traceId, seq);
    this.records += 1;
  }
}

/** Stand-in for the system under test: the three-phase job the model describes. */
class DemoJob {
  constructor() {
    this.phase = "idle";
    this.started = 0;
    this.completed = 0;
  }

  start() {
    this.phase = "running";
    this.started += 1;
  }

  /** @param {boolean} ok */
  finish(ok) {
    this.phase = ok ? "done" : "idle";
    this.completed += ok ? 1 : 0;
  }

  reset() {
    this.phase = "idle";
  }

  snapshot() {
    return { completed: this.completed, phase: this.phase, started: this.started };
  }
}

/** @param {{write(chunk: string): unknown}} out */
export function runDemo(out) {
  const emitter = new TraceEmitter(out);
  let job = new DemoJob();
  emitter.emit("demo_success", "init", job.snapshot());
  job.start();
  emitter.emit("demo_success", "start", job.snapshot());
  job.finish(true);
  emitter.emit("demo_success", "finish", job.snapshot(), { ok: true });
  job.reset();
  emitter.emit("demo_success", "reset", job.snapshot());

  job = new DemoJob();
  emitter.emit("demo_retry", "init", job.snapshot());
  job.start();
  emitter.emit("demo_retry", "start", job.snapshot());
  job.finish(false);
  emitter.emit("demo_retry", "finish", job.snapshot(), { ok: false });
  job.start();
  emitter.emit("demo_retry", "start", job.snapshot());
  job.finish(true);
  emitter.emit("demo_retry", "finish", job.snapshot(), { ok: true });
}

if (process.argv[1] && import.meta.url === pathToFileURL(realpathSync(process.argv[1])).href) {
  runDemo(process.stdout);
}
