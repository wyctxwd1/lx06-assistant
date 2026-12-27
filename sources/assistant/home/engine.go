package home

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"io"
	"strings"
	"time"
)

type Runner interface {
	Call(context.Context, any, ...string) error
}
type Request struct {
	Op     string `json:"op"`
	Target string `json:"target,omitempty"`
	Field  string `json:"field,omitempty"`
	Value  *bool  `json:"value,omitempty"`
}
type Outcome struct {
	Status  string `json:"status"`
	Message string `json:"message,omitempty"`
}
type Household struct {
	Catalog Catalog
	CLI     Runner
}

func (h Household) inventory() Outcome {
	lines := []string{}
	for _, r := range appliances {
		b, ok := h.Catalog[r.key]
		if !ok {
			continue
		}
		fields := []string{}
		for _, m := range metrics {
			if _, exists := b.Properties[m.key]; exists {
				fields = append(fields, m.name)
			}
		}
		s := r.label + "能查" + strings.Join(fields, "、")
		if b.Write {
			s += "，也能开关"
		}
		lines = append(lines, s)
	}
	if len(lines) == 0 {
		return Outcome{"unbound", "目前还没有绑定可直接查询的米家设备。"}
	}
	return Outcome{"read", strings.Join(lines, "。") + "。"}
}
func (h Household) Execute(ctx context.Context, q Request) Outcome {
	invalid := Outcome{"blocked", "这项设备操作没有执行。"}
	if h.Catalog.check() != nil || ctx.Err() != nil {
		return invalid
	}
	if q.Op == "inventory" && q.Target == "" && q.Field == "" && q.Value == nil {
		return h.inventory()
	}
	r, ok := role(q.Target)
	m, has := lookupMetric(q.Field)
	write := q.Op == "set"
	compare := q.Op == "compare"
	if !ok || !has || (!write && !compare && q.Op != "get") || (write || compare) != (q.Value != nil) || (write || compare) && m.key != "power" {
		return invalid
	}
	b, ok := h.Catalog[q.Target]
	if !ok {
		return Outcome{"unbound", r.label + "还没绑定米家直连，暂时读不到它的状态。"}
	}
	selector, ok := b.Properties[m.key]
	if !ok {
		return Outcome{"unsupported", r.label + "没有接入这项读数。"}
	}
	if !write {
		var out struct {
			DID        string
			SIID, PIID int
			Code       *int
			Value      json.RawMessage
		}
		err := h.CLI.Call(ctx, &out, "device", "get", "--id", b.DID, "--property", selector)
		if err == nil && out.DID == b.DID && out.Code != nil && *out.Code == 0 && fmt.Sprintf("%d.%d", out.SIID, out.PIID) == selector {
			if text, err := m.speak(r, out.Value); err == nil {
				if compare {
					var actual *bool
					if json.Unmarshal(out.Value, &actual) != nil || actual == nil || !b.Write {
						return invalid
					}
					if *actual == *q.Value {
						return Outcome{"verified", text + "不用再发开关指令。"}
					}
					return Outcome{"different", "当前状态与目标不同。"}
				}
				return Outcome{"read", text}
			}
		}
		return Outcome{"error", "暂时没读到" + r.label + "的状态。"}
	}
	if !b.Write {
		return Outcome{"blocked", r.label + "已设成只读，没有操作。"}
	}
	// One idempotent property write only. The CLI rechecks its own exact-ID policy
	// and performs read-back. Never retry a write or issue a second infrared signal.
	var ack struct {
		Accepted, Verified bool
		Code               *int
		Requested, Actual  *bool
	}
	want := *q.Value
	sent := h.CLI.Call(ctx, &ack, "device", "set", "--id", b.DID, "--property", selector, "--value", fmt.Sprint(want))
	if sent != nil || !ack.Accepted || ack.Code == nil || (*ack.Code != 0 && *ack.Code != 1) || ack.Requested == nil || *ack.Requested != want {
		return Outcome{"unknown", "没能确认" + r.label + "的操作结果，我没重复发。"}
	}
	if !ack.Verified || ack.Actual == nil || *ack.Actual != want {
		return Outcome{"accepted", "米家收到了指令，还没确认" + r.label + "的状态。"}
	}
	state := "关闭"
	if want {
		state = "打开"
	}
	return Outcome{"verified", "米家回报" + r.label + "已" + state + "。"}
}

func Serve(r io.Reader, w io.Writer) {
	answer := Outcome{"error", "米家暂时不可用，未重复操作。"}
	defer func() { _ = json.NewEncoder(w).Encode(answer) }()
	var q Request
	content, e := io.ReadAll(io.LimitReader(r, 1025))
	if e != nil || len(content) > 1024 {
		return
	}
	dec := json.NewDecoder(bytes.NewReader(content))
	dec.DisallowUnknownFields()
	if dec.Decode(&q) != nil || dec.Decode(new(any)) != io.EOF {
		return
	}
	cli, e := Local()
	if e != nil {
		return
	}
	cat, e := cli.load()
	if e != nil {
		return
	}
	ctx, cancel := context.WithTimeout(context.Background(), 8*time.Second)
	defer cancel()
	answer = (Household{Catalog: cat, CLI: cli}).Execute(ctx, q)
}
