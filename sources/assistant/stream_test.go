package main

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"strings"
	"testing"
)

func data(content any, f string) string {
	b, _ := json.Marshal(Obj{"choices": []Obj{{"delta": content, "finish_reason": f}}})
	return fmt.Sprintf("data: %s\n\n", b)
}

const doneLine = "data: [DONE]\n\n"

func TestEventFragmentsAndPrivateContent(t *testing.T) {
	first := "苏州有许多幽静的古典园林。"
	text := first + strings.Repeat("石桥下有小船穿过河浜。", 6)
	lines := ": ping\n\n" + data(Obj{"role": "assistant", "reasoning_content": "内部内容不要复述"}, "") + data(Obj{"content": text}, "") + data(Obj{}, "stop") + doneLine
	var out []string
	m, e := readStream(strings.NewReader(lines), func(s string) { out = append(out, s) })
	if e != nil || m.Content != text || len(out) != 1 || out[0] != first {
		t.Fatalf("preview %v, %v", out, e)
	}
	for _, item := range []string{"这是我的家庭住址。", "我这就帮你查一下。", "（不要念出来）", "我帮你打开了电视。", "我今天有点委屈。", "验证码是"} {
		if candidate(item+text) != "" {
			t.Fatal("early sensitive content")
		}
	}
}
func TestStreamToolsAreAtomic(t *testing.T) {
	call := func(i int, id, name, arg string) Obj {
		return Obj{"index": i, "id": id, "type": "function", "function": Obj{"name": name, "arguments": arg}}
	}
	first := data(Obj{"tool_calls": []Obj{call(0, "a", "read_home", "{"), call(1, "b", "read_modes", "{")}}, "")
	tail := data(Obj{"tool_calls": []Obj{call(1, "", "", "}"), call(0, "", "", "}")}}, "tool_calls")
	preview := func(string) { t.Fatal("tool preview") }
	m, e := readStream(strings.NewReader(first+tail+doneLine), preview)
	if e != nil || len(m.Calls) != 2 || m.Calls[1].Function.Name != "read_modes" || m.Calls[0].Function.Arguments != "{}" {
		t.Fatal(m, e)
	}
	for _, bad := range []string{
		first + tail, first + doneLine, first + data(Obj{}, "stop") + doneLine,
		first + data(Obj{"tool_calls": []Obj{call(0, "other", "", "}")}}, "tool_calls") + doneLine,
		tail + doneLine, data(Obj{"content": "未发送"}, "length") + doneLine, first + tail + doneLine + first,
		"data: bar\n\ndata: [DONE]\n\n", "data: {\"error\":{}}\n\n", strings.Repeat("a", 256<<10),
	} {
		m, e := readStream(strings.NewReader(bad), preview)
		if e == nil || len(m.Calls) > 0 || m.Content != "" {
			t.Fatal("accepted partial event")
		}
	}
}
func TestPrivatePipeSurvivesMalformedFrame(t *testing.T) {
	c := fake(t, []string{`{"choices":[{"message":{"role":"assistant","content":"完整回答"}}]}`})
	var b bytes.Buffer
	frames := `{"unknown":true}
{}{}
{"messages":[{"role":"user","content":"在吗"}]}
`
	if serveWorker(strings.NewReader(frames), &b, c) != nil {
		t.Fatal("worker")
	}
	dec := json.NewDecoder(&b)
	for i := 0; i < 3; i++ {
		var r Result
		if dec.Decode(&r) != nil || (i < 2) != (r.Error != "") || i == 2 && r.Answer != "完整回答" {
			t.Fatal(i, r)
		}
	}
}
func TestStructuredSourcesOnly(t *testing.T) {
	c := fake(t, nil)
	calls := 0
	c.transport = mock(func(req *http.Request) (*http.Response, error) {
		calls++
		body, _ := io.ReadAll(req.Body)
		if strings.Contains(string(body), "home_switch") || strings.Contains(string(body), "聊天历史") {
			t.Fatal("private input")
		}
		if !strings.Contains(string(body), "deepseek_web_search") {
			t.Fatal("missing search")
		}
		str := `{"choices":[{"message":{"content":"网页写着 https://example.com"}}]}`
		return &http.Response{StatusCode: 200, Header: http.Header{}, Body: io.NopCloser(strings.NewReader(str))}, nil
	})
	r, err := c.publicLookup(context.Background(), "博物馆几号闭馆")
	if err == nil || calls != 2 || r.Answer != "" || len(r.Links) != 0 {
		t.Fatal("invented source")
	}
	_, err = c.publicLookup(context.Background(), "我家的电视")
	if err == nil || calls != 2 {
		t.Fatal("private")
	}
}
