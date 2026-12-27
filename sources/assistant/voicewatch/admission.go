package main

import (
	"context"
	"encoding/json"
	"os"
	"time"
)

type availability int

const (
	forbidden availability = iota
	quiet
	speaking
)

// Fail closed when a firmware status field is absent. A paused or idle
// player does not own the next utterance; alarms and casting always do.
func playerStatus(raw []byte) availability {
	var o struct{ Info string }
	var s struct {
		Status *int
		Alarm  *int `json:"is_alarm"`
		MD     *int `json:"mdplay_status"`
	}
	if json.Unmarshal(raw, &o) != nil || json.Unmarshal([]byte(o.Info), &s) != nil ||
		s.Status == nil || s.Alarm == nil || s.MD == nil || *s.Alarm != 0 || *s.MD != 0 {
		return forbidden
	}
	if quietStatus(*s.Status) {
		return quiet
	}
	if *s.Status == 1 {
		return speaking
	}
	return forbidden
}
func playerState() availability {
	return playerStatus(command("/bin/ubus", "-t", "1", "call", "mediaplayer", "player_get_context"))
}
func playerSafe() bool { return playerState() == quiet }

// Admission starts on the same SSH channel that will carry speech.
// The stock watcher is the only component allowed to pause a matched
// stock response. This observer never sends playback commands.
type admission struct {
	id, wake string
	sawBusy  bool
	stable   time.Time
}

func (a *admission) check(now time.Time, elapsed time.Duration, cur turn, w string, state availability) string {
	if a.id == "" || !validID.MatchString(a.wake) || w != a.wake || cur.ID != a.id || !cur.Final || cur.Native {
		return "expired"
	}
	if state == forbidden {
		return "busy"
	}
	if state == speaking {
		a.sawBusy = true
		a.stable = time.Time{}
		return "wait"
	}
	// Avoid racing a late stream. Have a bounded fallback for stock
	// recognitions with no associated spoken response.
	if cur.Speech == "" && !cur.Finished && elapsed < 1150*time.Millisecond {
		return "wait"
	}
	if a.stable.IsZero() {
		a.stable = now
		return "wait"
	}
	window := 220 * time.Millisecond
	if a.sawBusy {
		window = 110 * time.Millisecond
	}
	if now.Sub(a.stable) >= window {
		return "ready"
	}
	return "wait"
}
func admit(ctx context.Context, id, w string) string {
	start := time.Now()
	gate := admission{id: id, wake: w}
	for time.Since(start) < 5500*time.Millisecond {
		if !allowed() {
			return "busy"
		}
		state := playerState()
		now := time.Now()
		result := gate.check(now, now.Sub(start), read(), wake(), state)
		if result != "wait" {
			return result
		}
		select {
		case <-ctx.Done():
			return "closed"
		case <-time.After(70 * time.Millisecond):
		}
	}
	return "busy"
}

func firstRequest(ctx context.Context, incoming <-chan control) (control, bool) {
	heartbeat := time.NewTimer(4 * time.Second)
	defer heartbeat.Stop()
	limit := time.NewTimer(34 * time.Second)
	defer limit.Stop()
	for {
		select {
		case req, ok := <-incoming:
			if !ok {
				return control{}, false
			}
			if req.Op == "ping" {
				heartbeat.Reset(4 * time.Second)
				continue
			}
			if req.Op == "listen" || req.Op == "handoff" {
				return req, req.N == 0 && req.Text == ""
			}
			if req.Op == "stream" {
				return req, req.Text == "" && req.N == 1
			}
			return req, req.Op == "speak" && req.N == 1 && len([]rune(req.Text)) <= 320 && req.Text != ""
		case <-heartbeat.C:
			return control{}, false
		case <-limit.C:
			return control{}, false
		case <-ctx.Done():
			return control{}, false
		}
	}
}

// Called immediately before creating the first player. A successful,
// already-authorized local operation can rotate the native event log.
// A different wake always wins, including when recognition is incomplete.
func owns(id, origin string) bool {
	if !unmuted() {
		return false
	}
	if current := wake(); current != "" && current != origin {
		return false
	}
	latest := read()
	return latest.ID == "" || latest.ID == id && !latest.Native
}

// Make sure a late speech response has a chance to drain. Never resume
// after a change of wake, a call, or a real device command.
func playbackReady(ctx context.Context, id, w string) bool {
	for i := 0; i < 14; i++ {
		if !owns(id, w) || !allowed() {
			return false
		}
		switch playerState() {
		case quiet:
			return true
		case forbidden:
			return false
		}
		select {
		case <-ctx.Done():
			return false
		case <-time.After(80 * time.Millisecond):
		}
	}
	return false
}

func noDecoder() bool {
	entries, e := os.ReadDir("/proc")
	if e != nil {
		return false
	}
	for _, f := range entries {
		name := f.Name()
		if len(name) == 0 || name[0] < '0' || name[0] > '9' {
			continue
		}
		cmd, _ := os.ReadFile("/proc/" + name + "/comm")
		s := string(cmd)
		if s == "arecord\n" || s == "miplayer\n" || s == "aplay\n" {
			return false
		}
	}
	return true
}
