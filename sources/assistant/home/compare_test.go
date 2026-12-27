package home

import (
	"context"
	"testing"
)

func TestComparePowerNeverSendsAnAction(t *testing.T) {
	on := true
	for _, sample := range []struct{ data, expected string }{
		{`{"did":"100001","siid":2,"piid":1,"code":0,"value":true}`, "verified"},
		{`{"did":"100001","siid":2,"piid":1,"code":0,"value":false}`, "different"},
		{`{"did":"100001","siid":2,"piid":1,"code":-1,"value":false}`, "error"},
		{`{"did":"100002","siid":2,"piid":1,"code":0,"value":false}`, "error"},
		{`{"did":"100001","siid":2,"piid":1,"code":0,"value":null}`, "error"},
		{`{"did":"100001","siid":2,"piid":1,"code":0,"value":"false"}`, "error"},
	} {
		f := &fake{data: sample.data}
		h := Household{station(t), f}
		out := h.Execute(context.Background(), Request{"compare", "living_light", "power", &on})
		if out.Status != sample.expected || len(f.calls) != 1 || f.calls[0][1] != "get" {
			t.Fatal(out, f.calls)
		}
	}
}
