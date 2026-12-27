package main

import (
	"bytes"
	"context"
	"encoding/base64"
	"encoding/binary"
	"os"
	"strings"
	"testing"
	"time"
)

func zeros(b int) control {
	return control{Op: "pcm", N: 1, Text: base64.StdEncoding.EncodeToString(make([]byte, b))}
}
func TestPCMIsolation(t *testing.T) {
	for _, c := range []control{{Op: "finish", Text: "0"}, zeros(1), zeros(3842), {Op: "pcm", Text: "!!!!"}, {Op: "failed"}, {Op: "finish", Text: "-1"}} {
		if newPCM().accept(c) {
			t.Fatal("invalid audio accepted")
		}
	}
	p := newPCM()
	a := bytes.Repeat([]byte{255, 127}, 1920)
	b := base64.StdEncoding.EncodeToString(a)
	if !p.accept(control{Op: "pcm", Text: b}) || !p.accept(zeros(3840)) || !p.accept(zeros(24)) {
		t.Fatal("packet rejected")
	}
	if p.accept(control{Op: "finish", Text: "7680"}) || !p.accept(control{Op: "finish", Text: "7704"}) || p.accept(zeros(3840)) {
		t.Fatal("framing")
	}
	ctx, cancel := context.WithCancel(context.Background())
	head, ok := firstPCM(ctx, p)
	var result bytes.Buffer
	if !ok || pipePCM(ctx, &result, head, p.frames) != nil || result.Len() != 7704 || binary.LittleEndian.Uint16(head) != 19660 {
		t.Fatal("gain or order")
	}
	cancel()
	if _, ok := firstPCM(ctx, newPCM()); ok {
		t.Fatal("late audio")
	}
	if pipePCM(ctx, &result, head, nil) == nil || result.Len() != 7704 {
		t.Fatal("wrote after stop")
	}
}
func TestRejectBadFirstMessage(t *testing.T) {
	for _, req := range []control{{Op: "stream", N: 0}, {Op: "stream", N: 1, Text: "x"}, {Op: "pcm", N: 1}, {Op: "stream", N: 1}} {
		q := make(chan control, 1)
		q <- req
		_, ok := firstRequest(context.Background(), q)
		if ok != (req.Op == "stream" && req.N == 1 && req.Text == "") {
			t.Fatal(req)
		}
	}
}
func TestEightKBFrame(t *testing.T) {
	r := strings.NewReader("{\"op\":\"pcm\",\"n\":2,\"text\":\"" + strings.Repeat("A", 5120) + "\"}\n")
	c := make(chan control, 1)
	readControls(r, c)
	if len(c) != 1 || len((<-c).Text) != 5120 {
		t.Fatal("packet too large for scanner")
	}
}

// Only exercise aplay's null device using zero samples. No sound, no mic,
// no route admission or persistent change.
func TestNullPCMOnLX06(t *testing.T) {
	if os.Getenv("LX06_SILENT_TEST") != "1" {
		t.Skip("manual silent check")
	}
	if !allowed() || !noDecoder() || !playerSafe() {
		t.Fatal("not idle")
	}
	for round := 0; round < 2; round++ {
		ctx, cancel := context.WithTimeout(context.Background(), 4*time.Second)
		p := newPCM()
		for j := 0; j < 6; j++ {
			if !p.accept(zeros(3840)) {
				t.Fatal("framing")
			}
		}
		if !p.accept(control{Op: "finish", Text: "23040"}) {
			t.Fatal("finish")
		}
		u := new(utterance)
		e := playPCM(ctx, p, u, "null", func(context.Context) bool { return true }, func() {
			if round == 1 {
				if !u.hold(true) || !u.hold(false) {
					t.Error("hold")
				}
			}
		})
		cancel()
		if e != nil {
			t.Fatal("unexpected pipeline", e)
		}
		t.Logf("clips zero=23040 sink=null round=%d", round)
	}
}
