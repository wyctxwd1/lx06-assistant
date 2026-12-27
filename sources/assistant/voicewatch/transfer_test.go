package main

import (
	"context"
	"testing"
	"time"
)

func TestNoMicrophoneAtHandoff(t *testing.T) {
	for _, ok := range []bool{true, false} {
		ch := make(chan control, 2)
		ch <- control{Op: "ping"}
		ch <- control{Op: "close"}
		drained, reported := false, false
		transfer(context.Background(), 9, ch, func() { drained = true }, func() bool {
			if !drained {
				t.Fatal("attempt while recording")
			}
			return ok
		}, func(m message) bool {
			if !drained || reported {
				t.Fatal("out of order")
			}
			reported = true
			if ok && (m.Kind != "drained" || m.N != 9) || !ok && m.Kind != "busy" {
				t.Fatal(m)
			}
			return true
		})
		if !reported {
			t.Fatal("no state")
		}
	}
}
func TestFirstControlAndNoHandoffReplay(t *testing.T) {
	q := make(chan control, 3)
	q <- control{Op: "handoff", N: 1}
	if _, ok := firstRequest(context.Background(), q); ok {
		t.Fatal("wrong generation")
	}
	q <- control{Op: "handoff"}
	if _, ok := firstRequest(context.Background(), q); !ok {
		t.Fatal("music as initial action")
	}
	q <- control{Op: "handoff"}
	ctx, cancel := context.WithTimeout(context.Background(), time.Second)
	defer cancel()
	count := 0
	transfer(ctx, 0, q, func() {}, func() bool { return true }, func(m message) bool { count++; return true })
	if count != 1 || ctx.Err() != nil {
		t.Fatal("unexpected grant")
	}
}
