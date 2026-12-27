package main

import (
	"strings"
	"testing"
)

func TestRouter(t *testing.T) {
	const sample = "1000 883680 470632 0.03 93040 27361528 1 1 1"
	h, ok := snapshotHealth(sample, 1000)
	if !ok || !strings.Contains(h.summary(), "可用459兆") {
		t.Fatal("summary", h)
	}
	for _, s := range []string{"", sample + " extra", sample + "1", strings.Replace(sample, "0.03", "NaN", 1), strings.Replace(sample, "470632", "1999999", 1)} {
		if _, ok := snapshotHealth(s, 1000); ok {
			t.Fatal("bad input", s)
		}
	}
	for _, n := range []int64{999, 1121} {
		if _, ok := snapshotHealth(sample, n); ok {
			t.Fatal("expiry")
		}
	}
	var call Call
	call.ID = "1"
	call.Function.Name = "read_router"
	tools := available("", Input{Native: true}, false, true)
	for _, args := range []string{`{"action":"reboot"}`, `{"action":"health","path":"abc"}`, `{"action":"clock"}`} {
		call.Function.Arguments = args
		if _, err := actionOf(call, tools); err == nil {
			t.Fatal("invalid router tool input", args)
		}
	}
	call.Function.Arguments = `{"action":"health"}`
	if _, err := actionOf(call, tools); err != nil {
		t.Fatal(err)
	}
	if _, err := actionOf(call, available("", Input{Native: true}, true, true)); err == nil {
		t.Fatal("web isolation")
	}
}
