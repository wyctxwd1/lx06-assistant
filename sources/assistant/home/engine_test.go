package home

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"
)

type fake struct {
	calls [][]string
	data  string
}

func (f *fake) Call(ctx context.Context, out any, argv ...string) error {
	f.calls = append(f.calls, argv)
	if f.data == "" {
		return errors.New("lost result")
	}
	return json.Unmarshal([]byte(f.data), out)
}

func sample() discovery {
	var d discovery
	const urn = "urn:miot-spec-v2:device:light:0000A001:example-1:1"
	d.Device = device{"100001", "一号灯", "test.light.demo", urn}
	d.Spec.Type = urn
	d.Spec.Services = []service{
		{IID: 2, Type: "urn:miot-spec-v2:service:light:00007802", Properties: []property{
			{IID: 1, Type: "urn:miot-spec-v2:property:on:00000006", Format: "bool", Access: []string{"read", "write"}},
			{IID: 3, Type: "urn:miot-spec-v2:property:brightness:0000000D", Format: "uint8", Access: []string{"read", "write"}, Range: []float64{1, 100, 1}},
		}},
		{IID: 3, Type: "urn:miot-spec-v2:service:indicator-light:00004", Properties: []property{
			{IID: 1, Type: "urn:miot-spec-v2:property:on:00000006", Format: "bool", Access: []string{"read", "write"}},
		}},
	}
	return d
}
func station(t *testing.T) Catalog {
	d := sample()
	b, e := discover(appliances[2], d.Device, d)
	if e != nil || b.Properties["power"] != "2.1" || b.Properties["brightness"] != "2.3" || !b.Write {
		t.Fatal("invalid discovery")
	}
	return Catalog{"living_light": b}
}
func TestHouseholdBoundary(t *testing.T) {
	on := true
	query := Request{"set", "living_light", "power", &on}
	for _, x := range []struct{ data, want string }{
		{`{"code":0,"accepted":true,"verified":true,"actual":true,"requested":true}`, "verified"},
		{`{"code":1,"accepted":true,"verified":false,"requested":true}`, "accepted"},
		{`{"code":1,"accepted":true,"verified":true,"actual":false,"requested":true}`, "accepted"},
		{`{"code":-1,"accepted":true,"verified":true,"actual":true,"requested":true}`, "unknown"},
		{`{"code":0,"accepted":true,"verified":true,"actual":false,"requested":false}`, "unknown"},
		{`{"code":0}`, "unknown"},
		{"", "unknown"},
	} {
		f := &fake{data: x.data}
		h := Household{station(t), f}
		res := h.Execute(context.Background(), query)
		if res.Status != x.want || len(f.calls) != 1 || !slices.Equal(f.calls[0], []string{"device", "set", "--id", "100001", "--property", "2.1", "--value", "true"}) {
			t.Fatal(res, f.calls)
		}
		if strings.Contains(res.Message, "100001") {
			t.Fatal("private identifier")
		}
	}
}

func TestHomeRejectsHazards(t *testing.T) {
	on := true
	valid := Request{"set", "living_light", "power", &on}
	ctx := context.Background()
	f := &fake{}
	h := Household{station(t), f}
	for _, q := range []Request{
		{"set", "door", "power", &on}, {"get", "living_light", "power", &on}, {"set", "living_light", "brightness", &on},
		{"action", "living_light", "power", &on}, {"set", "living_light", "power", nil}, {"set", "tv", "power", &on},
		{"get", "living_light", "property.2.1", nil}, {"set", "../", "power", &on},
	} {
		h.Execute(ctx, q)
	}
	if h.Execute(ctx, Request{Op: "inventory"}).Status != "read" {
		t.Fatal("inventory")
	}
	for _, b := range []Binding{{DID: "abc"}, {Model: "lock", Type: "urn:miot-spec-v2:device:lock:abc", DID: "foo", Write: true, Properties: map[string]string{"power": "2.1"}}} {
		h.Catalog = Catalog{"living_light": b}
		if h.Execute(ctx, valid).Status != "blocked" {
			t.Fatal("invalid binding")
		}
	}
	h.Catalog = station(t)
	canceled, cancel := context.WithCancel(ctx)
	cancel()
	h.Execute(canceled, valid)
	b := h.Catalog["living_light"]
	b.Write = false
	h.Catalog["living_light"] = b
	if h.Execute(ctx, valid).Status != "blocked" || len(f.calls) > 0 {
		t.Fatal("attempted write")
	}
}
func TestBlindOrAmbiguousCannotWrite(t *testing.T) {
	for _, action := range []string{"missing", "ambiguous", "write_only", "wrong_type", "renamed", "fake_urn"} {
		d := sample()
		switch action {
		case "missing":
			d.Spec.Services[0].Properties = d.Spec.Services[0].Properties[1:]
		case "ambiguous":
			d.Spec.Services = append(d.Spec.Services, d.Spec.Services[0])
		case "write_only":
			d.Spec.Services[0].Properties[0].Access = []string{"write"}
		case "wrong_type":
			d.Spec.Services[0].Properties[0].Format = "int"
		case "renamed":
			d.Spec.Services[0].Type = "urn:miot-spec-v2:service:camera:aa"
		case "fake_urn":
			d.Spec.Type = "urn:miot-spec-v2:device:lock:aa"
		}
		b, e := discover(appliances[2], d.Device, d)
		if e == nil && (b.Write || b.Properties["power"] != "") {
			t.Fatal(action)
		}
	}
}
func TestHomeReadback(t *testing.T) {
	for _, x := range []struct{ data, want string }{
		{`{"did":"100001","siid":2,"piid":1,"code":0,"value":false}`, "read"},
		{`{"did":"100001","siid":2,"piid":1,"code":0,"value":true}`, "read"},
		{`{"did":"100002","siid":2,"piid":1,"code":0,"value":true}`, "error"},
		{`{"did":"100001","siid":2,"piid":2,"code":0,"value":true}`, "error"},
		{`{"did":"100001","siid":2,"piid":1,"code":0,"value":"turn on"}`, "error"},
		{`{"did":"100001","siid":2,"piid":1,"value":false}`, "error"},
	} {
		f := &fake{data: x.data}
		h := Household{station(t), f}
		res := h.Execute(context.Background(), Request{Op: "get", Target: "living_light", Field: "power"})
		if res.Status != x.want || len(f.calls) != 1 || f.calls[0][1] != "get" {
			t.Fatal(res)
		}
	}
}
func TestOwnerAndStorage(t *testing.T) {
	dir, _ := filepath.EvalSymlinks(t.TempDir())
	_ = os.Chmod(dir, 0700)
	a := &localCLI{dir: dir}
	if e := a.save(station(t)); e != nil {
		t.Fatal(e)
	}
	if c, e := a.load(); e != nil || len(c) != 1 {
		t.Fatal(e)
	}
	p := filepath.Join(dir, "bindings.json")
	_ = os.Chmod(p, 0644)
	if _, e := a.load(); e == nil {
		t.Fatal("broad file permissions")
	}
	_ = os.Remove(p)
	if e := os.Symlink("/dev/null", p); e != nil {
		t.Fatal(e)
	}
	if _, e := a.load(); e == nil {
		t.Fatal("link")
	}
	if strings.Contains(safeLabel("test\u001b\n\u202E"), "\u001b") {
		t.Fatal("unsafe terminal output")
	}
}
func TestHomeInput(t *testing.T) {
	for _, s := range []string{`{"op":"get","did":"100"}`, strings.Repeat("x", 1025), `{}{}`} {
		var out bytes.Buffer
		Serve(strings.NewReader(s), &out)
		if !strings.Contains(out.String(), `"status":"error"`) {
			t.Fatal(fmt.Sprint(out.String()))
		}
	}
}
