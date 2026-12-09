// Factonio formal starter: stdlib-only JSONL boundary-trace emitter for the `factonio_starter` model.
//
// Copy TraceEmitter next to the code you model and call Emit right after each boundary action, passing a
// snapshot of the model's state_vars. Every record is one compact, sorted-key JSON line (args omitted when
// empty, no ts), byte-identical to the Python, JS, Go and Rust starters; it is hand-serialized because
// encoding/json HTML-escapes <, > and & by default. Invalid input returns an error and writes nothing.
//
// Run the demo and replay it against the model (from the repository root):
//
//	go run .factonio/formal/factonio_starter_trace_emitter.go > .factonio/formal/factonio_starter_demo.jsonl
//	hermes factonio harness verify-trace . --config .factonio/formal/factonio_starter_trace.json \
//	  --trace .factonio/formal/factonio_starter_demo.jsonl
package main

import (
	"fmt"
	"io"
	"os"
	"regexp"
	"sort"
	"strconv"
	"strings"
)

var (
	identRE       = regexp.MustCompile(`^[A-Za-z_][A-Za-z0-9_]{0,63}$`)
	traceIDRE     = regexp.MustCompile(`^[A-Za-z0-9_][A-Za-z0-9_.:-]{0,127}$`)
	quintReserved = map[string]bool{
		"module": true, "import": true, "export": true, "from": true, "as": true, "const": true, "var": true,
		"val": true, "def": true, "pure": true, "action": true, "run": true, "temporal": true, "nondet": true,
		"assume": true, "type": true, "if": true, "else": true, "and": true, "or": true, "not": true,
		"all": true, "any": true, "implies": true, "iff": true, "true": true, "false": true, "match": true,
		"Set": true, "List": true, "Map": true, "Bool": true, "Int": true, "Nat": true, "Rec": true,
		"Tup": true, "str": true, "int": true, "bool": true,
	}
)

const (
	maxSafeInt   = 1<<53 - 1
	maxLineBytes = 65536
	maxRecords   = 2000
)

// isIdent reports an ASCII identifier of <= 64 chars that is no Quint reserved word.
func isIdent(text string) bool { return identRE.MatchString(text) && !quintReserved[text] }

// scalarJSON returns the canonical JSON of a bool, an integer within +/-(2^53-1) or a printable-ASCII string
// without '"' or '\', plus its kind.
func scalarJSON(value any, label string) (string, string, error) {
	switch v := value.(type) {
	case bool:
		return strconv.FormatBool(v), "bool", nil
	case int:
		return intJSON(int64(v), label)
	case int64:
		return intJSON(v, label)
	case string:
		for i := 0; i < len(v); i++ {
			if v[i] < 0x20 || v[i] > 0x7e || v[i] == '"' || v[i] == '\\' {
				return "", "", fmt.Errorf("%s: strings must be printable ASCII without '\"' or '\\'", label)
			}
		}
		return `"` + v + `"`, "string", nil
	}
	return "", "", fmt.Errorf("%s: unsupported value type %T", label, value)
}

func intJSON(v int64, label string) (string, string, error) {
	if v < -maxSafeInt || v > maxSafeInt {
		return "", "", fmt.Errorf("%s: integer outside +/-(2^53-1)", label)
	}
	return strconv.FormatInt(v, 10), "int", nil
}

func listItems(value any) ([]any, bool) {
	switch v := value.(type) {
	case []any:
		return v, true
	case []bool:
		return toAny(v), true
	case []int:
		return toAny(v), true
	case []int64:
		return toAny(v), true
	case []string:
		return toAny(v), true
	}
	return nil, false
}

func toAny[T any](items []T) []any {
	out := make([]any, len(items))
	for i, item := range items {
		out[i] = item
	}
	return out
}

func valueJSON(value any, label string) (string, error) {
	items, isList := listItems(value)
	if !isList {
		text, _, err := scalarJSON(value, label)
		return text, err
	}
	parts := make([]string, len(items))
	kinds := map[string]bool{}
	for i, item := range items {
		text, kind, err := scalarJSON(item, fmt.Sprintf("%s[%d]", label, i))
		if err != nil {
			return "", err
		}
		parts[i], kinds[kind] = text, true
	}
	if len(kinds) > 1 {
		return "", fmt.Errorf("%s: list items must share one type", label)
	}
	return "[" + strings.Join(parts, ",") + "]", nil
}

func fieldMembers(fields map[string]any, label string) ([]string, error) {
	keys := make([]string, 0, len(fields))
	for key := range fields {
		keys = append(keys, key)
	}
	sort.Strings(keys)
	members := make([]string, len(keys))
	for i, key := range keys {
		if !isIdent(key) {
			return nil, fmt.Errorf("%s: key %q is not an identifier", label, key)
		}
		text, err := valueJSON(fields[key], label+"."+key)
		if err != nil {
			return nil, err
		}
		members[i] = `"` + key + `":` + text
	}
	return members, nil
}

// TraceEmitter writes schema-v1 trace records; seq counts from 1 per trace_id, whose first event must be init.
type TraceEmitter struct {
	out     io.Writer
	seqs    map[string]int
	records int
}

// NewTraceEmitter returns an emitter writing JSONL to out.
func NewTraceEmitter(out io.Writer) *TraceEmitter {
	return &TraceEmitter{out: out, seqs: map[string]int{}}
}

// Emit validates and writes one record; args may be nil.
func (e *TraceEmitter) Emit(traceID, event string, state, args map[string]any) error {
	if e.records >= maxRecords {
		return fmt.Errorf("more than %d records", maxRecords)
	}
	if !traceIDRE.MatchString(traceID) {
		return fmt.Errorf("trace_id %q is not allowed", traceID)
	}
	if !isIdent(event) {
		return fmt.Errorf("event %q is not an identifier", event)
	}
	seq := e.seqs[traceID] + 1
	stateMembers, err := fieldMembers(state, "state")
	if err != nil {
		return err
	}
	argMembers, err := fieldMembers(args, "args")
	if err != nil {
		return err
	}
	if seq == 1 && event != "init" {
		return fmt.Errorf("trace %q must start with init", traceID)
	}
	if event == "init" && len(argMembers) > 0 {
		return fmt.Errorf("init takes no args")
	}
	head := ""
	if len(argMembers) > 0 {
		head = `"args":{` + strings.Join(argMembers, ",") + `},`
	}
	line := "{" + head + `"event":"` + event + `","seq":` + strconv.Itoa(seq) + `,"state":{` +
		strings.Join(stateMembers, ",") + `},"trace_id":"` + traceID + `"}`
	if len(line) > maxLineBytes {
		return fmt.Errorf("record exceeds %d bytes", maxLineBytes)
	}
	if _, err := io.WriteString(e.out, line+"\n"); err != nil {
		return err
	}
	e.seqs[traceID] = seq
	e.records++
	return nil
}

// demoJob stands in for the system under test: the three-phase job the model describes.
type demoJob struct {
	phase              string
	started, completed int
}

func newDemoJob() *demoJob { return &demoJob{phase: "idle"} }

func (j *demoJob) start() { j.phase, j.started = "running", j.started+1 }

func (j *demoJob) finish(ok bool) {
	j.phase = "idle"
	if ok {
		j.phase, j.completed = "done", j.completed+1
	}
}

func (j *demoJob) reset() { j.phase = "idle" }

func (j *demoJob) snapshot() map[string]any {
	return map[string]any{"completed": j.completed, "phase": j.phase, "started": j.started}
}

func runDemo(out io.Writer) error {
	emitter := NewTraceEmitter(out)
	steps := []struct {
		traceID, event string
		act            func(*demoJob)
		args           map[string]any
	}{
		{"demo_success", "init", nil, nil},
		{"demo_success", "start", (*demoJob).start, nil},
		{"demo_success", "finish", func(j *demoJob) { j.finish(true) }, map[string]any{"ok": true}},
		{"demo_success", "reset", (*demoJob).reset, nil},
		{"demo_retry", "init", nil, nil},
		{"demo_retry", "start", (*demoJob).start, nil},
		{"demo_retry", "finish", func(j *demoJob) { j.finish(false) }, map[string]any{"ok": false}},
		{"demo_retry", "start", (*demoJob).start, nil},
		{"demo_retry", "finish", func(j *demoJob) { j.finish(true) }, map[string]any{"ok": true}},
	}
	job := newDemoJob()
	for _, s := range steps {
		if s.event == "init" {
			job = newDemoJob()
		} else {
			s.act(job)
		}
		if err := emitter.Emit(s.traceID, s.event, job.snapshot(), s.args); err != nil {
			return err
		}
	}
	return nil
}

func main() {
	if err := runDemo(os.Stdout); err != nil {
		fmt.Fprintln(os.Stderr, "error:", err)
		os.Exit(1)
	}
}
