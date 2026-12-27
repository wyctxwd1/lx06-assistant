package main

import (
	"context"
	"time"
)

// A transfer never starts a media request. It only grants a brief period
// for the controller to submit its one prevalidated operation. Keep the
// matching process available for ActionScope after recording has ended.
func transfer(ctx context.Context, seq int, ch <-chan control, drain func(), safe func() bool, emit func(message) bool) {
	drain()
	if ctx.Err() != nil || !safe() {
		emit(message{Kind: "busy"})
		return
	}
	if !emit(message{Kind: "drained", N: seq}) {
		return
	}
	expiry := time.NewTimer(15 * time.Second)
	defer expiry.Stop()
	pulse := time.NewTimer(3 * time.Second)
	defer pulse.Stop()
	for {
		select {
		case <-ctx.Done():
			return
		case <-expiry.C:
			return
		case <-pulse.C:
			return
		case cmd, ok := <-ch:
			if !ok || cmd.Op != "ping" {
				return
			}
			pulse.Reset(3 * time.Second)
		}
	}
}
