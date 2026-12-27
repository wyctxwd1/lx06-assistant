package main

import (
	"context"
	"os"
	"testing"
)

func TestToolRules(t *testing.T) {
	opt := Input{Native: true, Propose: true}
	var c Call
	c.ID = "test1"
	c.Function.Name = "ask_xiaoai"
	c.Function.Arguments = `{"action":"clock"}`
	if a, e := actionOf(c, available("小爱报时", opt, false, false)); e != nil || a != "clock" {
		t.Fatal("missing native clock")
	}
	c.Function.Arguments = `{"action":"open","text":"other"}`
	if _, e := actionOf(c, available("小爱", opt, false, false)); e == nil {
		t.Fatal("unexpected input")
	}
	c.Function.Name = "propose_home"
	if _, e := actionOf(c, available("打开空调", opt, false, true)); e == nil {
		t.Fatal("legacy tool")
	}
	opt.Text = "打开空调"
	rpc := `{"choices":[{"message":{"tool_calls":[{"id":"test1","function":{"name":"speaker_action","arguments":"{\"action\":\"ac_on\"}"}}]}}]}`
	r, e := new(Book).run(context.Background(), opt, fake(t, []string{rpc}))
	if e != nil || r.Operation == nil || r.Operation.Action != "ac_on" || r.Answer != "" {
		t.Fatal(e, r)
	}
	data, e := os.ReadFile("prompt.txt")
	if e != nil || string(data) != prompt {
		t.Fatal("prompt out of date")
	}
}
