package main

import (
	"bytes"
	"context"
	"errors"
	"strings"
	"sync"
	"testing"
	"time"
)

func TestAvailability(t *testing.T) {
	for raw, want := range map[string]availability{
		`{"info":"{\"status\":0,\"is_alarm\":0,\"mdplay_status\":0}"}`: quiet,
		`{"info":"{\"status\":1,\"is_alarm\":0,\"mdplay_status\":0}"}`: speaking,
		`{"info":"{\"status\":2,\"is_alarm\":1,\"mdplay_status\":0}"}`: forbidden,
		`{"info":"{\"status\":2,\"is_alarm\":0,\"mdplay_status\":1}"}`: forbidden,
		`{"info":"{\"status\":2}"}`:                                    forbidden,
		"{}":                                                           forbidden,
	} {
		if playerStatus([]byte(raw)) != want {
			t.Fatal(raw)
		}
	}
}
func TestAdmissionTimeline(t *testing.T) {
	base := time.Now()
	cur := turn{ID: "req", Final: true}
	a := admission{id: cur.ID, wake: "first"}
	check := func(ms int, s availability, want string) {
		t.Helper()
		age := time.Duration(ms) * time.Millisecond
		if got := a.check(base.Add(age), age, cur, "first", s); got != want {
			t.Fatalf("%d: got %s want %s", ms, got, want)
		}
	}
	check(0, quiet, "wait")
	check(450, quiet, "wait")
	cur.Speech = "native"
	check(500, quiet, "wait")
	check(600, speaking, "wait")
	check(790, quiet, "wait")
	check(950, quiet, "ready")
	check(980, forbidden, "busy")
	cur.Native = true
	check(1000, quiet, "expired")
	cur.Native = false
	if a.check(base.Add(2*time.Second), 2*time.Second, cur, "other", quiet) != "expired" {
		t.Fatal("foreign wake")
	}
}
func TestNoSpeechDeadline(t *testing.T) {
	a := admission{id: "req", wake: "w"}
	start := time.Now()
	for _, delay := range []time.Duration{0, 900, 1150, 1400} {
		elapsed := delay * time.Millisecond
		got := a.check(start.Add(elapsed), elapsed, turn{ID: "req", Final: true}, "w", quiet)
		if (got == "ready") != (delay == 1400) {
			t.Fatal(delay, got)
		}
	}
}
func TestKeepaliveBeforeFirst(t *testing.T) {
	q := make(chan control, 3)
	q <- control{Op: "ping"}
	q <- control{Op: "ping"}
	q <- control{Op: "speak", N: 1, Text: "你好"}
	if req, ok := firstRequest(context.Background(), q); !ok || req.Text != "你好" {
		t.Fatal("lost first response")
	}
	q <- control{Op: "speak", N: 2, Text: "非首句"}
	if _, ok := firstRequest(context.Background(), q); ok {
		t.Fatal("ignored sequence")
	}
}
func TestBinarySamples(t *testing.T) {
	audio := bytes.Repeat([]byte{'\n', 0, '}', '{'}, packetSize/4)
	var b bytes.Buffer
	if !writePCM(&b, audio) || b.Bytes()[0] != 0 || !bytes.Equal(b.Bytes()[1:], audio) {
		t.Fatal("frame damaged")
	}
	if writePCM(&b, audio[:packetSize-1]) {
		t.Fatal("short packet accepted")
	}
}

const interview = "先说最值得去的苏州园林。早上可以从河边的老街开始逛，沿着水巷慢慢走到拙政园。下午去附近的博物馆。"

func TestChunkContract(t *testing.T) {
	for _, text := range []string{"我在。", interview, "一段没有标点的话" + strings.Repeat("描述", 63), "他想写一段开场白，内容是「我们今天要介绍的地方。是在长江边上的古城。」我觉得改成轻松的口吻会更自然。"} {
		ps := parts(text)
		if strings.Join(ps, "") != text || len(ps) > 3 {
			t.Fatalf("changed wording: %v", ps)
		}
		for _, p := range ps {
			if strings.Count(p, "「") != strings.Count(p, "」") {
				t.Fatal("cut quoted text")
			}
		}
	}
	if len(parts(interview)) < 2 || len([]rune(parts(interview)[0])) > 30 {
		t.Fatal("did not yield first sentence")
	}
}
func TestPrefetchAndCleanup(t *testing.T) {
	for _, stopAtFirst := range []bool{true, false} {
		ctx, cancel := context.WithTimeout(context.Background(), 2*time.Second)
		var lock sync.Mutex
		files := map[string]bool{}
		rendering := []string{}
		queued := make(chan struct{})
		i := 0
		p := playback{
			synth: func(_ context.Context, text string) (string, error) {
				lock.Lock()
				defer lock.Unlock()
				files[text] = true
				if len(files) > 2 {
					t.Error("too many files")
				}
				i++
				if i == 2 {
					close(queued)
				}
				return text, nil
			},
			render: func(_ context.Context, _ *utterance, text string, start func()) error {
				start()
				rendering = append(rendering, text)
				select {
				case <-queued:
				case <-ctx.Done():
					t.Error("no synthesis while playing")
				}
				if stopAtFirst {
					cancel()
				}
				return nil
			},
			remove: func(f string) error { lock.Lock(); defer lock.Unlock(); delete(files, f); return nil },
		}
		var events []message
		err := p.run(ctx, control{N: 1, Text: interview}, new(utterance), func(m message) { events = append(events, m) })
		cancel()
		if len(files) > 0 {
			t.Fatal("leaked synthesis", files)
		}
		if stopAtFirst {
			if !errors.Is(err, context.Canceled) || len(rendering) != 1 {
				t.Fatal("played after cancellation", rendering, err)
			}
		} else {
			if err != nil || strings.Join(rendering, "") != interview || len(events) < 2 || events[1].Chars != len([]rune(rendering[0])) {
				t.Fatal("unordered segments", rendering, err, events)
			}
		}
	}
}
func TestFailureCleansUp(t *testing.T) {
	removed := make(chan string, 3)
	p := playback{
		synth:  func(_ context.Context, text string) (string, error) { return text, nil },
		render: func(context.Context, *utterance, string, func()) error { return errPlayer },
		remove: func(f string) error { removed <- f; return nil },
	}
	if err := p.run(context.Background(), control{Text: interview}, new(utterance), func(message) {}); err != errPlayer || len(removed) < 1 {
		t.Fatal(err)
	}
}
