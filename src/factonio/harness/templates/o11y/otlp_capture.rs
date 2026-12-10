// Factonio o11y starter: std-only span capture that serializes OTLP/JSON for the `otel_traces` Report Parser.
//
// Copy `Capture` next to the code you trace: create one capture per service, wrap each unit of work in
// `start_span` / `end_span`, then `write` the capture (one `ExportTraceServiceRequest`, compact JSON on one line).
// Spans use wall-clock nanoseconds; Rust's std has no CSPRNG, so ids hash the time and a per-capture counter
// through `RandomState` (unique within the capture, not cryptographic). Only ended spans are exported, in start
// order. Attribute values map `Str` -> stringValue, `Bool` -> boolValue, `Int` (i64) -> intValue and finite
// `Float` -> doubleValue; invalid input returns `Err(String)`. The demo document is byte-identical to the
// Python, JS, Go and Rust starters.
//
// Run the demo (from the repository root):
//   rustc --edition 2021 -o "${TMPDIR:-/tmp}/otlp_capture" .factonio/o11y/otlp_capture.rs
//   "${TMPDIR:-/tmp}/otlp_capture"                                       # print it
//   "${TMPDIR:-/tmp}/otlp_capture" --out build/factonio/o11y/spans.json  # write it (creates parent dirs)
#![allow(dead_code)] // the demo exercises only part of the copyable API

use std::collections::hash_map::RandomState;
use std::collections::{BTreeMap, HashSet};
use std::fmt::Write as _;
use std::hash::{BuildHasher, Hasher};
use std::io::Write as _;
use std::path::Path;
use std::sync::atomic::{AtomicU64, Ordering};
use std::time::{SystemTime, UNIX_EPOCH};

const SCOPE_NAME: &str = "factonio.otlp_capture";
const MAX_ID_ATTEMPTS: usize = 64;
const DEMO_SERVICE: &str = "factonio-o11y-demo";
const DEMO_START_NS: u64 = 1_700_000_000_000_000_000;
static NEXT_CAPTURE_ID: AtomicU64 = AtomicU64::new(1);

/// An attribute value.
#[derive(Clone, Debug)]
pub enum AttrValue {
    Str(String),
    Bool(bool),
    Int(i64),
    Float(f64),
}

impl From<&str> for AttrValue {
    fn from(v: &str) -> Self {
        AttrValue::Str(v.to_string())
    }
}
impl From<bool> for AttrValue {
    fn from(v: bool) -> Self {
        AttrValue::Bool(v)
    }
}
impl From<i64> for AttrValue {
    fn from(v: i64) -> Self {
        AttrValue::Int(v)
    }
}
impl From<f64> for AttrValue {
    fn from(v: f64) -> Self {
        AttrValue::Float(v)
    }
}

fn quote(text: &str) -> String {
    let mut out = String::from("\"");
    for unit in text.encode_utf16() {
        match unit {
            0x22 | 0x5c => {
                out.push('\\');
                out.push(unit as u8 as char);
            }
            0x20..=0x7e => out.push(unit as u8 as char),
            _ => {
                let _ = write!(out, "\\u{:04x}", unit);
            }
        }
    }
    out.push('"');
    out
}

fn any_value(value: &AttrValue) -> Result<String, String> {
    Ok(match value {
        AttrValue::Bool(v) => format!("{{\"boolValue\":{}}}", v),
        AttrValue::Int(v) => format!("{{\"intValue\":\"{}\"}}", v),
        AttrValue::Float(v) if v.is_finite() => format!("{{\"doubleValue\":{}}}", v),
        AttrValue::Float(_) => return Err("float attribute values must be finite".to_string()),
        AttrValue::Str(v) => format!("{{\"stringValue\":{}}}", quote(v)),
    })
}

fn hex(bytes: &[u8]) -> String {
    bytes.iter().map(|b| format!("{:02x}", b)).collect()
}

fn wall_clock_ns() -> u64 {
    SystemTime::now().duration_since(UNIX_EPOCH).map(|d| d.as_nanos() as u64).unwrap_or(0)
}

/// A handle to one span of the `Capture` that started it; any other capture rejects it.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct SpanRef {
    capture_id: u64,
    index: usize,
}

struct SpanData {
    trace_id: Vec<u8>,
    span_id: Vec<u8>,
    parent_id: Option<Vec<u8>>,
    name: String,
    start_ns: u64,
    end_ns: Option<u64>,
    is_error: bool,
    attributes: BTreeMap<String, String>,
}

impl SpanData {
    fn otlp_json(&self, end_ns: u64) -> String {
        let attrs: Vec<String> = self
            .attributes
            .iter()
            .map(|(k, v)| format!("{{\"key\":{},\"value\":{}}}", quote(k), v))
            .collect();
        let parent = match &self.parent_id {
            Some(id) => format!(",\"parentSpanId\":\"{}\"", hex(id)),
            None => String::new(),
        };
        format!(
            "{{\"traceId\":\"{}\",\"spanId\":\"{}\"{},\"name\":{},\"startTimeUnixNano\":\"{}\",\"endTimeUnixNano\":\"{}\",\
             \"attributes\":[{}],\"status\":{{\"code\":{}}}}}",
            hex(&self.trace_id),
            hex(&self.span_id),
            parent,
            quote(&self.name),
            self.start_ns,
            end_ns,
            attrs.join(","),
            if self.is_error { 2 } else { 0 }
        )
    }
}

/// Collects the spans of one service. `clock` returns Unix nanoseconds; `new_id(n)` returns `n` bytes.
pub struct Capture {
    capture_id: u64,
    service_name: String,
    clock: Box<dyn FnMut() -> u64>,
    new_id: Box<dyn FnMut(usize) -> Vec<u8>>,
    spans: Vec<SpanData>,
    ids: HashSet<Vec<u8>>,
}

impl Capture {
    /// A capture using the wall clock and `RandomState`-hashed ids.
    pub fn new(service_name: &str) -> Result<Self, String> {
        let mut counter: u64 = 0;
        let new_id = move |n: usize| {
            let mut out = Vec::with_capacity(n + 8);
            while out.len() < n {
                counter += 1;
                let mut hasher = RandomState::new().build_hasher();
                hasher.write_u64(wall_clock_ns());
                hasher.write_u64(counter);
                out.extend_from_slice(&hasher.finish().to_le_bytes());
            }
            out.truncate(n);
            out
        };
        Self::with_sources(service_name, Box::new(wall_clock_ns), Box::new(new_id))
    }

    pub fn with_sources(
        service_name: &str,
        clock: Box<dyn FnMut() -> u64>,
        new_id: Box<dyn FnMut(usize) -> Vec<u8>>,
    ) -> Result<Self, String> {
        if service_name.is_empty() {
            return Err("service_name must be a non-empty string".to_string());
        }
        Ok(Capture {
            capture_id: NEXT_CAPTURE_ID.fetch_add(1, Ordering::Relaxed),
            service_name: service_name.to_string(),
            clock,
            new_id,
            spans: Vec::new(),
            ids: HashSet::new(),
        })
    }

    fn fresh_id(&mut self, size: usize) -> Result<Vec<u8>, String> {
        for _ in 0..MAX_ID_ATTEMPTS {
            let raw = (self.new_id)(size);
            if raw.len() == size && raw.iter().any(|b| *b != 0) && !self.ids.contains(&raw) {
                self.ids.insert(raw.clone());
                return Ok(raw);
            }
        }
        Err(format!("could not draw a fresh {}-byte id", size))
    }

    fn span(&mut self, span: SpanRef) -> Result<&mut SpanData, String> {
        if span.capture_id != self.capture_id {
            return Err("span handle does not belong to this capture".to_string());
        }
        self.spans.get_mut(span.index).ok_or_else(|| "unknown span".to_string())
    }

    /// Starts a span; `None` as `parent` starts a new trace.
    pub fn start_span(
        &mut self,
        name: &str,
        attributes: &[(&str, AttrValue)],
        parent: Option<SpanRef>,
    ) -> Result<SpanRef, String> {
        if name.is_empty() {
            return Err("span name must be a non-empty string".to_string());
        }
        let encoded = encode_attributes(attributes)?;
        let (trace_id, parent_id) = match parent {
            Some(p) => {
                let data = self.span(p)?;
                (data.trace_id.clone(), Some(data.span_id.clone()))
            }
            None => (self.fresh_id(16)?, None),
        };
        let span_id = self.fresh_id(8)?;
        let start_ns = (self.clock)();
        self.spans.push(SpanData {
            trace_id,
            span_id,
            parent_id,
            name: name.to_string(),
            start_ns,
            end_ns: None,
            is_error: false,
            attributes: encoded,
        });
        Ok(SpanRef { capture_id: self.capture_id, index: self.spans.len() - 1 })
    }

    /// Validates every value first, then sets them all (an error sets none).
    pub fn set_attributes(&mut self, span: SpanRef, attributes: &[(&str, AttrValue)]) -> Result<(), String> {
        let encoded = encode_attributes(attributes)?;
        self.span(span)?.attributes.extend(encoded);
        Ok(())
    }

    /// Ends `span`, as an error span when `is_error` is true.
    pub fn end_span(&mut self, span: SpanRef, is_error: bool) -> Result<(), String> {
        let data = self.span(span)?;
        if data.end_ns.is_some() {
            return Err(format!("span {:?} already ended", data.name));
        }
        let now = (self.clock)();
        let data = self.span(span)?;
        data.end_ns = Some(now.max(data.start_ns));
        data.is_error = is_error;
        Ok(())
    }

    /// Every ended span as one compact OTLP/JSON line.
    pub fn to_otlp_json(&self) -> String {
        let spans: Vec<String> =
            self.spans.iter().filter_map(|s| s.end_ns.map(|end| s.otlp_json(end))).collect();
        format!(
            "{{\"resourceSpans\":[{{\"resource\":{{\"attributes\":[{{\"key\":\"service.name\",\"value\":{{\"stringValue\":{}}}}}]}},\
             \"scopeSpans\":[{{\"scope\":{{\"name\":\"{}\"}},\"spans\":[{}]}}]}}]}}\n",
            quote(&self.service_name),
            SCOPE_NAME,
            spans.join(",")
        )
    }

    /// Writes `to_otlp_json` to `path`, creating its parent directories.
    pub fn write(&self, path: &str) -> std::io::Result<()> {
        if let Some(parent) = Path::new(path).parent() {
            std::fs::create_dir_all(parent)?;
        }
        std::fs::write(path, self.to_otlp_json())
    }
}

fn encode_attributes(attributes: &[(&str, AttrValue)]) -> Result<BTreeMap<String, String>, String> {
    let mut out = BTreeMap::new();
    for (key, value) in attributes {
        if key.is_empty() {
            return Err("attribute keys must be non-empty strings".to_string());
        }
        out.insert(key.to_string(), any_value(value)?);
    }
    Ok(out)
}

fn demo_capture() -> Result<Capture, String> {
    let mut ticks = vec![0u64, 1, 3, 5].into_iter();
    let mut counters: BTreeMap<usize, u8> = BTreeMap::new();
    let clock = move || DEMO_START_NS + ticks.next().unwrap_or(0) * 1_000_000;
    let new_id = move |n: usize| {
        let count = counters.entry(n).or_insert(0);
        *count += 1;
        let mut out = vec![0u8; n];
        out[n - 1] = *count;
        out
    };
    let mut capture = Capture::with_sources(DEMO_SERVICE, Box::new(clock), Box::new(new_id))?;
    let root = capture.start_span("GET /smoke", &[("http.route", "/smoke".into())], None)?;
    let child = capture.start_span("render", &[], Some(root))?;
    capture.end_span(child, false)?;
    capture.end_span(root, false)?;
    Ok(capture)
}

fn run(args: &[String]) -> Result<(), String> {
    let capture = demo_capture()?;
    match args {
        [] => std::io::stdout().write_all(capture.to_otlp_json().as_bytes()).map_err(|e| e.to_string()),
        [flag, path] if flag == "--out" && !path.is_empty() => capture.write(path).map_err(|e| e.to_string()),
        _ => Err("usage: otlp_capture [--out <path>]".to_string()),
    }
}

fn main() {
    let args: Vec<String> = std::env::args().skip(1).collect();
    if let Err(err) = run(&args) {
        eprintln!("error: {err}");
        std::process::exit(2);
    }
}
