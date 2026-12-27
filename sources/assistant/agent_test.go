package main

import (
	"context"
	"fmt"
	"os"
	"path/filepath"
	"runtime"
	"strings"
	"testing"
	"time"
)

func TestStepTools(t *testing.T) {
	c := fake(t, []string{`{"choices":[{"message":{"role":"assistant","content":"","tool_calls":[{"id":"t1","type":"function","function":{"name":"home_switch","arguments":"{}"}}]}}]}`})
	r, err := c.step(context.Background(), &AgentStep{Messages: []Obj{{"role": "user", "content": "开一下电视"}}})
	if err != nil || len(r.Calls) != 1 || r.Calls[0].ID != "t1" || r.Calls[0].Name != "home_switch" {
		t.Fatal(r, err)
	}
}
func TestSnapshotOfflineAndStale(t *testing.T) {
	if runtime.GOOS != "darwin" {
		t.Skip()
	}
	c := fake(t, nil)
	if _, err := c.step(context.Background(), &AgentStep{Snapshot: "arbitrary"}); err == nil {
		t.Fatal("unknown snapshot accepted")
	}
	for _, offset := range []int64{0, 300} {
		row := fmt.Sprintf("%d 900000 450000 0.10 20000 5000000 1 1 1", time.Now().Unix()-offset)
		if err := os.WriteFile(filepath.Join(c.dir, "mx8500.sample"), []byte(row), 0600); err != nil {
			t.Fatal(err)
		}
		r, err := c.step(context.Background(), &AgentStep{Snapshot: "health"})
		if err != nil || strings.Contains(r.Answer, "OpenClash") != (offset == 0) {
			t.Fatal(err, r)
		}
	}
}
