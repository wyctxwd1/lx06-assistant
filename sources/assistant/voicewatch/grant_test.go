package main

import "testing"

func TestGrantExactlyOnce(t *testing.T) {
	turn0 := turn{ID: "w1", Final: true}
	if !grant("w1", "w1", "w0", "w0", turn0) {
		t.Fatal("same wake rejected")
	}
	for _, tt := range []struct {
		requested, active, start, now string
		latest                        turn
	}{
		{"w1", "", "w0", "w0", turn0},
		{"w1", "w1", "w0", "w2", turn0},
		{"w1", "w1", "w0", "w0", turn{ID: "w2", Final: true}},
		{"w1", "w1", "w0", "w0", turn{ID: "w1", Final: true, Native: true}},
		{"w1", "w1", "w0", "w0", turn{ID: "w1"}},
		{"w 1", "w 1", "w0", "w0", turn{ID: "w 1", Final: true}},
	} {
		if grant(tt.requested, tt.active, tt.start, tt.now, tt.latest) {
			t.Fatal("unauthorized replay", tt)
		}
	}
}
