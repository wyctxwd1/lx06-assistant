package main

import (
	"context"
	"os/exec"
	"testing"
	"time"
)

// Exercise the same signals on a harmless process owned by this test only.
// No audio output, mic, speaker SSH, or interaction with a system player.
func TestScopedHoldReleaseAndCancel(t *testing.T) {
	for _, resume := range []bool{true, false} {
		ctx, cancel := context.WithTimeout(context.Background(), 4*time.Second)
		cmd := exec.CommandContext(ctx, "/bin/sleep", "0.16")
		u := new(utterance)
		if err := u.start(ctx, cmd); err != nil {
			cancel()
			t.Fatal(err)
		}
		if !u.hold(true) || !u.hold(true) {
			cancel()
			t.Fatal("hold")
		}
		done := make(chan error, 1)
		go func() { err := cmd.Wait(); u.detach(); done <- err }()
		select {
		case <-done:
			cancel()
			t.Fatal("didn't suspend our child")
		case <-time.After(260 * time.Millisecond):
		}
		if resume {
			if !u.hold(false) {
				cancel()
				t.Fatal("release")
			}
		} else {
			cancel()
		}
		select {
		case err := <-done:
			if (err == nil) != resume {
				cancel()
				t.Fatalf("resume=%v: %v", resume, err)
			}
		case <-time.After(1500 * time.Millisecond):
			cancel()
			t.Fatal("child leaked")
		}
		cancel()
	}
}

func TestCancelledWhileLoading(t *testing.T) {
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	u := new(utterance)
	u.hold(true)
	cmd := exec.CommandContext(ctx, "/bin/sleep", "1")
	cancel()
	if u.start(ctx, cmd) == nil || cmd.Process != nil {
		t.Fatal("stale speech started")
	}
}

func TestPlaybackBudgetExcludesHold(t *testing.T) {
	ctx, stop := context.WithCancel(context.Background())
	defer stop()
	u := new(utterance)
	cmd := exec.CommandContext(ctx, "/bin/sleep", "5")
	if err := u.start(ctx, cmd); err != nil {
		t.Fatal(err)
	}
	defer func() { stop(); cmd.Wait(); u.detach() }()
	if !u.hold(true) {
		t.Fatal("hold")
	}
	go u.limitPlayback(ctx, stop, 150*time.Millisecond)
	select {
	case <-ctx.Done():
		t.Fatal("paused time charged")
	case <-time.After(290 * time.Millisecond):
	}
	if !u.hold(false) {
		t.Fatal("release")
	}
	select {
	case <-ctx.Done():
	case <-time.After(time.Second):
		t.Fatal("running time unbounded")
	}
}
