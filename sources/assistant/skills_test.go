package main

import (
	"context"
	"strings"
	"testing"
)

func TestPlanAbsentFromHistoryAndWeb(t *testing.T) {
	const rpc = `{"choices":[{"message":{"tool_calls":[{"id":"act","function":{"name":"speaker_action","arguments":"{\\"action\\":\\"play_music\\",\\"value\\":\\"轻音乐\\"}"}}]}}]}`
	call := strings.ReplaceAll(rpc, `\\`, `\`)
	in := Input{Text: "我想听点轻音乐", Native: true, Spoken: true, Live: true, Memory: true}
	b := new(Book)
	r, err := b.run(context.Background(), in, fake(t, []string{call}))
	if err != nil || r.Operation == nil || r.Operation.Action != "play_music" || r.Operation.Value != "轻音乐" || len(b.Topics) != 0 {
		t.Fatal(err, r)
	}
	for _, name := range []string{"native_handoff", "unknown"} {
		_, err = b.run(context.Background(), in, fake(t, []string{strings.Replace(call, "speaker_action", name, 1)}))
		if err == nil {
			t.Fatal("invalid call", name)
		}
	}
	for _, action := range []string{"exec", "pay", "reboot", "post", "next_wake"} {
		if _, err = b.run(context.Background(), in, fake(t, []string{strings.Replace(call, "play_music", action, 1)})); err == nil {
			t.Fatal(action)
		}
	}
	for _, q := range []Input{{Text: "音乐", Native: true}, {Text: "音乐", Native: true, Spoken: true}, {Text: "联网查", Mode: "search", Native: true, Spoken: true, Live: true}} {
		if _, err = b.run(context.Background(), q, fake(t, []string{call})); err == nil {
			t.Fatal("unauthorized")
		}
	}
}
