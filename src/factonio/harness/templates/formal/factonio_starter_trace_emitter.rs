// Factonio formal starter: std-only JSONL boundary-trace emitter for the `factonio_starter` model.
//
// Copy `TraceEmitter` next to the code you model and call `emit` right after each boundary action, passing a
// snapshot of the model's `state_vars`. Every record is one compact, sorted-key JSON line (`args` omitted when
// empty, no `ts`), byte-identical to the Python, JS, Go and Rust starters. Invalid input returns `Err(String)`
// and writes nothing.
//
// Run the demo and replay it against the model (from the repository root):
//   rustc --edition 2021 -o "${TMPDIR:-/tmp}/factonio_starter_trace_emitter" \
//     .factonio/formal/factonio_starter_trace_emitter.rs
//   "${TMPDIR:-/tmp}/factonio_starter_trace_emitter" > .factonio/formal/factonio_starter_demo.jsonl
//   hermes factonio harness verify-trace . --config .factonio/formal/factonio_starter_trace.json \
//     --trace .factonio/formal/factonio_starter_demo.jsonl

use std::collections::BTreeMap;
use std::io::{self, Write};

const MAX_SAFE_INT: i64 = (1 << 53) - 1;
const MAX_LINE_BYTES: usize = 65536;
const MAX_RECORDS: usize = 2000;
const QUINT_RESERVED: [&str; 39] = [
    "module", "import", "export", "from", "as", "const", "var", "val", "def", "pure", "action", "run", "temporal", "nondet",
    "assume", "type", "if", "else", "and", "or", "not", "all", "any", "implies", "iff", "true", "false",
    "match", "Set", "List", "Map", "Bool", "Int", "Nat", "Rec", "Tup", "str", "int", "bool",
];

/// A trace value: floats, null and objects are unrepresentable; nested lists are rejected at emit time.
#[derive(Clone, Debug)]
pub enum Value {
    Bool(bool),
    Int(i64),
    Str(String),
    // The demo never builds a list; it is part of the value contract for copied emitters.
    #[allow(dead_code)]
    List(Vec<Value>),
}

fn is_ident(text: &str) -> bool {
    let bytes = text.as_bytes();
    !bytes.is_empty()
        && bytes.len() <= 64
        && (bytes[0].is_ascii_alphabetic() || bytes[0] == b'_')
        && bytes.iter().all(|b| b.is_ascii_alphanumeric() || *b == b'_')
        && !QUINT_RESERVED.contains(&text)
}

fn is_trace_id(text: &str) -> bool {
    let bytes = text.as_bytes();
    !bytes.is_empty()
        && bytes.len() <= 128
        && (bytes[0].is_ascii_alphanumeric() || bytes[0] == b'_')
        && bytes.iter().all(|b| b.is_ascii_alphanumeric() || b"_.:-".contains(b))
}

/// The canonical JSON of one scalar and its kind.
fn scalar_json(value: &Value, label: &str) -> Result<(String, &'static str), String> {
    match value {
        Value::Bool(b) => Ok((b.to_string(), "bool")),
        Value::Int(i) if (-MAX_SAFE_INT..=MAX_SAFE_INT).contains(i) => Ok((i.to_string(), "int")),
        Value::Int(_) => Err(format!("{label}: integer outside +/-(2^53-1)")),
        Value::Str(s) if s.bytes().all(|b| (0x20..=0x7e).contains(&b) && b != b'"' && b != b'\\') => {
            Ok((format!("\"{s}\""), "str"))
        }
        Value::Str(_) => Err(format!("{label}: strings must be printable ASCII without '\"' or '\\'")),
        Value::List(_) => Err(format!("{label}: lists must not nest")),
    }
}

fn value_json(value: &Value, label: &str) -> Result<String, String> {
    let Value::List(items) = value else {
        return scalar_json(value, label).map(|(text, _)| text);
    };
    let mut parts = Vec::with_capacity(items.len());
    let mut kinds = Vec::new();
    for (idx, item) in items.iter().enumerate() {
        let (text, kind) = scalar_json(item, &format!("{label}[{idx}]"))?;
        parts.push(text);
        if !kinds.contains(&kind) {
            kinds.push(kind);
        }
    }
    if kinds.len() > 1 {
        return Err(format!("{label}: list items must share one type"));
    }
    Ok(format!("[{}]", parts.join(",")))
}

fn field_members(fields: &[(&str, Value)], label: &str) -> Result<Vec<String>, String> {
    let mut sorted = BTreeMap::new();
    for (key, value) in fields {
        if !is_ident(key) {
            return Err(format!("{label}: key {key:?} is not an identifier"));
        }
        if sorted.insert(*key, value_json(value, &format!("{label}.{key}"))?).is_some() {
            return Err(format!("{label}: duplicate key {key:?}"));
        }
    }
    Ok(sorted.into_iter().map(|(key, text)| format!("\"{key}\":{text}")).collect())
}

/// Writes schema-v1 trace records; `seq` counts from 1 per `trace_id`, whose first event must be `init`.
pub struct TraceEmitter<W: Write> {
    out: W,
    seqs: BTreeMap<String, u64>,
    records: usize,
}

impl<W: Write> TraceEmitter<W> {
    pub fn new(out: W) -> Self {
        TraceEmitter { out, seqs: BTreeMap::new(), records: 0 }
    }

    pub fn emit(&mut self, trace_id: &str, event: &str, state: &[(&str, Value)], args: &[(&str, Value)])
        -> Result<(), String> {
        if self.records >= MAX_RECORDS {
            return Err(format!("more than {MAX_RECORDS} records"));
        }
        if !is_trace_id(trace_id) {
            return Err(format!("trace_id {trace_id:?} is not allowed"));
        }
        if !is_ident(event) {
            return Err(format!("event {event:?} is not an identifier"));
        }
        let seq = self.seqs.get(trace_id).copied().unwrap_or(0) + 1;
        let state_members = field_members(state, "state")?;
        let arg_members = field_members(args, "args")?;
        if seq == 1 && event != "init" {
            return Err(format!("trace {trace_id:?} must start with init"));
        }
        if event == "init" && !arg_members.is_empty() {
            return Err("init takes no args".to_string());
        }
        let head = if arg_members.is_empty() { String::new() } else { format!("\"args\":{{{}}},", arg_members.join(",")) };
        let line = format!("{{{head}\"event\":\"{event}\",\"seq\":{seq},\"state\":{{{}}},\"trace_id\":\"{trace_id}\"}}",
                           state_members.join(","));
        if line.len() > MAX_LINE_BYTES {
            return Err(format!("record exceeds {MAX_LINE_BYTES} bytes"));
        }
        self.out.write_all(format!("{line}\n").as_bytes()).map_err(|err| err.to_string())?;
        self.seqs.insert(trace_id.to_string(), seq);
        self.records += 1;
        Ok(())
    }
}

/// Stand-in for the system under test: the three-phase job the model describes.
struct DemoJob {
    phase: &'static str,
    started: i64,
    completed: i64,
}

impl DemoJob {
    fn new() -> Self {
        DemoJob { phase: "idle", started: 0, completed: 0 }
    }

    fn start(&mut self) {
        self.phase = "running";
        self.started += 1;
    }

    fn finish(&mut self, ok: bool) {
        self.phase = if ok { "done" } else { "idle" };
        self.completed += i64::from(ok);
    }

    fn reset(&mut self) {
        self.phase = "idle";
    }

    fn snapshot(&self) -> Vec<(&'static str, Value)> {
        vec![
            ("completed", Value::Int(self.completed)),
            ("phase", Value::Str(self.phase.to_string())),
            ("started", Value::Int(self.started)),
        ]
    }
}

fn run_demo<W: Write>(out: W) -> Result<(), String> {
    let mut emitter = TraceEmitter::new(out);
    let ok = |flag: bool| vec![("ok", Value::Bool(flag))];
    let mut job = DemoJob::new();
    emitter.emit("demo_success", "init", &job.snapshot(), &[])?;
    job.start();
    emitter.emit("demo_success", "start", &job.snapshot(), &[])?;
    job.finish(true);
    emitter.emit("demo_success", "finish", &job.snapshot(), &ok(true))?;
    job.reset();
    emitter.emit("demo_success", "reset", &job.snapshot(), &[])?;

    job = DemoJob::new();
    emitter.emit("demo_retry", "init", &job.snapshot(), &[])?;
    job.start();
    emitter.emit("demo_retry", "start", &job.snapshot(), &[])?;
    job.finish(false);
    emitter.emit("demo_retry", "finish", &job.snapshot(), &ok(false))?;
    job.start();
    emitter.emit("demo_retry", "start", &job.snapshot(), &[])?;
    job.finish(true);
    emitter.emit("demo_retry", "finish", &job.snapshot(), &ok(true))
}

fn main() {
    if let Err(err) = run_demo(io::stdout().lock()) {
        eprintln!("error: {err}");
        std::process::exit(1);
    }
}
