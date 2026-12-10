// Factonio o11y starter: stdlib-only span capture that serializes OTLP/JSON for the `otel_traces` Report Parser.
//
// Copy Capture next to the code you trace: create one capture per service, wrap each unit of work in
// StartSpan / End, then Write the capture (one ExportTraceServiceRequest, compact JSON on one line). Spans use
// wall-clock nanoseconds and crypto/rand ids unique within the capture; only ended spans are exported, in start
// order. Attribute values map string -> stringValue, bool -> boolValue, int / int32 / int64 -> intValue and finite
// float64 -> doubleValue; anything else returns an error. It is hand-serialized (encoding/json HTML-escapes <, >
// and &), so the demo document is byte-identical to the Python, JS, Go and Rust starters.
//
// Run the demo (from the repository root):
//
//	go run .factonio/o11y/otlp_capture.go                                       # print it
//	go run .factonio/o11y/otlp_capture.go --out build/factonio/o11y/spans.json  # write it (creates parent dirs)
package main

import (
	"crypto/rand"
	"encoding/hex"
	"errors"
	"fmt"
	"math"
	"os"
	"path/filepath"
	"sort"
	"strconv"
	"strings"
	"time"
	"unicode/utf16"
)

const (
	scopeName     = "factonio.otlp_capture"
	maxIDAttempts = 64
	demoService   = "factonio-o11y-demo"
	demoStartNs   = uint64(1700000000000000000)
)

func quote(text string) string {
	var b strings.Builder
	b.WriteByte('"')
	for _, unit := range utf16.Encode([]rune(text)) {
		switch {
		case unit == '"' || unit == '\\':
			b.WriteByte('\\')
			b.WriteByte(byte(unit))
		case unit >= 0x20 && unit <= 0x7e:
			b.WriteByte(byte(unit))
		default:
			fmt.Fprintf(&b, "\\u%04x", unit)
		}
	}
	b.WriteByte('"')
	return b.String()
}

func anyValue(value any) (string, error) {
	switch v := value.(type) {
	case bool:
		return `{"boolValue":` + strconv.FormatBool(v) + "}", nil
	case int:
		return `{"intValue":"` + strconv.FormatInt(int64(v), 10) + `"}`, nil
	case int32:
		return `{"intValue":"` + strconv.FormatInt(int64(v), 10) + `"}`, nil
	case int64:
		return `{"intValue":"` + strconv.FormatInt(v, 10) + `"}`, nil
	case float64:
		if math.IsNaN(v) || math.IsInf(v, 0) {
			return "", errors.New("float attribute values must be finite")
		}
		return `{"doubleValue":` + strconv.FormatFloat(v, 'g', -1, 64) + "}", nil
	case string:
		return `{"stringValue":` + quote(v) + "}", nil
	}
	return "", fmt.Errorf("unsupported attribute value type %T", value)
}

// Span is one span of a Capture; create it with Capture.StartSpan.
type Span struct {
	capture    *Capture
	traceID    []byte
	spanID     []byte
	parentID   []byte
	name       string
	startNs    uint64
	endNs      uint64
	ended      bool
	isError    bool
	attributes map[string]string
}

// SetAttributes validates every value first, then sets them all (an error sets none).
func (s *Span) SetAttributes(attributes map[string]any) error {
	encoded := map[string]string{}
	for key, value := range attributes {
		if key == "" {
			return errors.New("attribute keys must be non-empty strings")
		}
		text, err := anyValue(value)
		if err != nil {
			return err
		}
		encoded[key] = text
	}
	for key, text := range encoded {
		s.attributes[key] = text
	}
	return nil
}

// End ends the span, as an error span when isError is true.
func (s *Span) End(isError bool) error {
	if s.ended {
		return fmt.Errorf("span %q already ended", s.name)
	}
	s.endNs = s.capture.Clock()
	if s.endNs < s.startNs {
		s.endNs = s.startNs
	}
	s.ended, s.isError = true, isError
	return nil
}

func (s *Span) otlpJSON() string {
	keys := make([]string, 0, len(s.attributes))
	for key := range s.attributes {
		keys = append(keys, key)
	}
	sort.Strings(keys)
	attrs := make([]string, 0, len(keys))
	for _, key := range keys {
		attrs = append(attrs, `{"key":`+quote(key)+`,"value":`+s.attributes[key]+"}")
	}
	parent := ""
	if s.parentID != nil {
		parent = `,"parentSpanId":"` + hex.EncodeToString(s.parentID) + `"`
	}
	code := 0
	if s.isError {
		code = 2
	}
	return fmt.Sprintf(`{"traceId":"%s","spanId":"%s"%s,"name":%s,"startTimeUnixNano":"%d","endTimeUnixNano":"%d",`+
		`"attributes":[%s],"status":{"code":%d}}`, hex.EncodeToString(s.traceID), hex.EncodeToString(s.spanID),
		parent, quote(s.name), s.startNs, s.endNs, strings.Join(attrs, ","), code)
}

// Capture collects the spans of one service. Clock returns Unix nanoseconds; NewID returns n random bytes.
type Capture struct {
	ServiceName string
	Clock       func() uint64
	NewID       func(n int) ([]byte, error)
	spans       []*Span
	ids         map[string]bool
}

// NewCapture returns a capture using the wall clock and crypto/rand ids.
func NewCapture(serviceName string) (*Capture, error) {
	if serviceName == "" {
		return nil, errors.New("serviceName must be a non-empty string")
	}
	return &Capture{
		ServiceName: serviceName,
		Clock:       func() uint64 { return uint64(time.Now().UnixNano()) },
		NewID: func(n int) ([]byte, error) {
			b := make([]byte, n)
			_, err := rand.Read(b)
			return b, err
		},
		ids: map[string]bool{},
	}, nil
}

func (c *Capture) freshID(size int) ([]byte, error) {
	for i := 0; i < maxIDAttempts; i++ {
		raw, err := c.NewID(size)
		if err != nil {
			return nil, err
		}
		key := hex.EncodeToString(raw)
		if len(raw) == size && strings.Trim(key, "0") != "" && !c.ids[key] {
			c.ids[key] = true
			return raw, nil
		}
	}
	return nil, fmt.Errorf("could not draw a fresh %d-byte id", size)
}

// StartSpan starts a span; a nil parent starts a new trace.
func (c *Capture) StartSpan(name string, attributes map[string]any, parent *Span) (*Span, error) {
	if name == "" {
		return nil, errors.New("span name must be a non-empty string")
	}
	if parent != nil && parent.capture != c {
		return nil, errors.New("parent must be a span of this capture")
	}
	span := &Span{capture: c, name: name, attributes: map[string]string{}}
	if err := span.SetAttributes(attributes); err != nil {
		return nil, err
	}
	var err error
	if parent != nil {
		span.traceID, span.parentID = parent.traceID, parent.spanID
	} else if span.traceID, err = c.freshID(16); err != nil {
		return nil, err
	}
	if span.spanID, err = c.freshID(8); err != nil {
		return nil, err
	}
	span.startNs = c.Clock()
	c.spans = append(c.spans, span)
	return span, nil
}

// OTLPJSON serializes every ended span as one compact OTLP/JSON line.
func (c *Capture) OTLPJSON() string {
	spans := []string{}
	for _, s := range c.spans {
		if s.ended {
			spans = append(spans, s.otlpJSON())
		}
	}
	return `{"resourceSpans":[{"resource":{"attributes":[{"key":"service.name","value":{"stringValue":` +
		quote(c.ServiceName) + `}}]},"scopeSpans":[{"scope":{"name":"` + scopeName + `"},"spans":[` +
		strings.Join(spans, ",") + "]}]}]}\n"
}

// Write writes OTLPJSON to path, creating its parent directories.
func (c *Capture) Write(path string) error {
	if err := os.MkdirAll(filepath.Dir(path), 0o755); err != nil {
		return err
	}
	return os.WriteFile(path, []byte(c.OTLPJSON()), 0o644)
}

func demoCapture() (*Capture, error) {
	ticks := []uint64{0, 1, 3, 5}
	counters := map[int]byte{}
	capture, err := NewCapture(demoService)
	if err != nil {
		return nil, err
	}
	capture.Clock = func() uint64 {
		ms := ticks[0]
		ticks = ticks[1:]
		return demoStartNs + ms*1000000
	}
	capture.NewID = func(n int) ([]byte, error) {
		counters[n]++
		out := make([]byte, n)
		out[n-1] = counters[n]
		return out, nil
	}
	root, err := capture.StartSpan("GET /smoke", map[string]any{"http.route": "/smoke"}, nil)
	if err != nil {
		return nil, err
	}
	child, err := capture.StartSpan("render", nil, root)
	if err != nil {
		return nil, err
	}
	if err := child.End(false); err != nil {
		return nil, err
	}
	return capture, root.End(false)
}

func run(args []string) error {
	capture, err := demoCapture()
	if err != nil {
		return err
	}
	switch {
	case len(args) == 0:
		_, err = os.Stdout.WriteString(capture.OTLPJSON())
		return err
	case len(args) == 2 && args[0] == "--out" && args[1] != "":
		return capture.Write(args[1])
	}
	return errors.New("usage: otlp_capture.go [--out <path>]")
}

func main() {
	if err := run(os.Args[1:]); err != nil {
		fmt.Fprintln(os.Stderr, "error:", err)
		os.Exit(2)
	}
}
