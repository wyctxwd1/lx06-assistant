package main

import (
	"context"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

type mock func(*http.Request) (*http.Response, error)

func (m mock) RoundTrip(r *http.Request) (*http.Response, error) { return m(r) }
func fake(t *testing.T, data []string) *Cloud {
	dir := t.TempDir()
	os.WriteFile(filepath.Join(dir, "deepseek.key"), []byte("local-test-only"), 0600)
	i := 0
	return &Cloud{dir: dir, transport: mock(func(r *http.Request) (*http.Response, error) {
		if r.URL.Host != "api.deepseek.com" || i >= len(data) {
			t.Fatal("unexpected call")
		}
		body, _ := io.ReadAll(r.Body)
		if strings.Contains(string(body), "local-test-only") {
			t.Fatal("secret in payload")
		}
		if i == 1 && len(data) == 2 && strings.Contains(data[0], "speaker_status") && !strings.Contains(string(body), "speaker_status") {
			t.Fatal("missing reply")
		}
		if i > 0 && !strings.Contains(data[0], "speaker_status") && !strings.Contains(data[0], "tool_calls") && strings.Contains(string(body), "\"tools\"") {
			t.Fatal("draft repair unexpectedly granted tools")
		}
		out := data[i]
		i++
		return &http.Response{StatusCode: 200, Body: io.NopCloser(strings.NewReader(out)), Header: http.Header{}}, nil
	})}
}
func TestModes(t *testing.T) {
	for q, e := range map[string]string{"你好": "", "帮我分析": "low", "深度思考": "high", "联网查下天气": ""} {
		r := Obj{}
		thinking(r, q)
		if got, _ := r["reasoning_effort"].(string); got != e {
			t.Fatal(q, r)
		}
	}
}
func TestBook(t *testing.T) {
	b := new(Book)
	b.local("记住偏爱短句")
	b.local("新建话题 电视")
	for i := 0; i < 12; i++ {
		b.record(*b.find("电视"), "问", fmt.Sprint(i))
	}
	b.local("新建话题 电影")
	b.local("继续话题 电视")
	if b.Active != "电视" || len(b.find("电视").Turns) != 10 || b.find("电视").Turns[0].A != "2" {
		t.Fatal(b)
	}
	b.prune(time.Now().Unix() + 901)
	if b.Active != "" || len(b.Topics) != 2 {
		t.Fatal(b)
	}
	b.prune(time.Now().Unix() + 8*86400)
	if len(b.Topics) != 0 || len(b.Notes) != 1 {
		t.Fatal(b)
	}
	b.local("清除记忆")
	if len(b.Notes) > 0 {
		t.Fatal(b)
	}
}
func TestSearchPolicy(t *testing.T) {
	for _, tc := range []struct {
		q               string
		offer, required bool
	}{
		{"海水为什么是咸的", true, false}, {"周末上海天气如何", true, false},
		{"联网查一下最新固件", true, true}, {"不要联网查上海天气", false, false},
		{"我家电视怎么卡了", false, false},
	} {
		c := fake(t, nil)
		c.transport = mock(func(r *http.Request) (*http.Response, error) {
			data, _ := io.ReadAll(r.Body)
			if strings.Contains(string(data), "deepseek_web_search") != tc.offer || strings.Contains(string(data), "本轮未联网查询") {
				t.Fatal(tc.q)
			}
			return &http.Response{StatusCode: 200, Body: io.NopCloser(strings.NewReader(`{"choices":[{"message":{"content":"普通回答"}}]}`))}, nil
		})
		_, err := c.answer(context.Background(), tc.q, nil, nil, Input{})
		if (err != nil) != tc.required {
			t.Fatal(tc.q, err)
		}
	}
}
func TestAutomaticSearch(t *testing.T) {
	c := fake(t, nil)
	n := 0
	c.transport = mock(func(r *http.Request) (*http.Response, error) {
		d, _ := io.ReadAll(r.Body)
		s := string(d)
		n++
		reply := ""
		switch n {
		case 1:
			if !strings.Contains(s, "ask_xiaoai") || !strings.Contains(s, "search_public") || strings.Contains(s, "deepseek_web_search") {
				t.Fatal("tools")
			}
			reply = `{"choices":[{"message":{"tool_calls":[{"id":"s","function":{"name":"search_public","arguments":"{\"query\":\"上海明天天气\"}"}}]}}]}`
		case 2:
			if strings.Contains(s, "householdNote") || strings.Contains(s, "previousTurn") || strings.Contains(s, "ask_xiaoai") || !strings.Contains(s, "deepseek_web_search") || !strings.Contains(s, "上海明天天气") {
				t.Fatal("search isolation")
			}
			reply = `{"choices":[{"message":{"content":"有雨","annotations":[{"url_citation":{"url":"https://example.org/source"}}]}}]}`
		default:
			t.Fatal("too many calls")
		}
		return &http.Response{StatusCode: 200, Body: io.NopCloser(strings.NewReader(reply))}, nil
	})
	result, err := c.answer(context.Background(), "明天呢", []Turn{{Q: "previousTurn", A: "上海"}}, []string{"householdNote"}, Input{Native: true})
	if err != nil || n != 2 || !strings.Contains(result.Source, "example.org") {
		t.Fatal(err, n, result)
	}
	var call Call
	call.ID = "1"
	call.Function.Name = "search_public"
	opts := available("", Input{Native: true}, false, true)
	for _, args := range []string{`{"query":"局域网"}`, `{"query":"我的账号"}`, `{"query":"192.0.2.7"}`, `{"query":"天气","other":""}`, `{}`} {
		call.Function.Arguments = args
		if _, e := publicQuestion(Message{Calls: []Call{call}}, opts); e == nil {
			t.Fatal("query violation")
		}
		if _, e := actionOf(call, opts); e == nil {
			t.Fatal("action mixup")
		}
	}
	call.Function.Arguments = `{"query":"天气"}`
	if _, e := publicQuestion(Message{Calls: []Call{call}}, available("", Input{Native: true}, false, false)); e == nil {
		t.Fatal("unauthorized")
	}
	if _, e := publicQuestion(Message{Calls: []Call{call, call}}, opts); e == nil {
		t.Fatal("multiple tools")
	}
}

func TestDeliberateOnce(t *testing.T) {
	c := fake(t, nil)
	n := 0
	c.transport = mock(func(r *http.Request) (*http.Response, error) {
		n++
		body, _ := io.ReadAll(r.Body)
		if n > 2 || strings.Contains(string(body), "deliberate") != (n == 1) || strings.Contains(string(body), "propose_home") || (n == 2 && !strings.Contains(string(body), `"reasoning_effort":"high"`)) {
			t.Fatal("unbounded or unsafe tool")
		}
		reply := `{"choices":[{"message":{"tool_calls":[{"id":"first","function":{"name":"deliberate","arguments":"{\"action\":\"high\"}"}}]}}]}`
		if n == 2 {
			reply = `{"choices":[{"message":{"content":"好的"}}]}`
		}
		return &http.Response{StatusCode: 200, Body: io.NopCloser(strings.NewReader(reply))}, nil
	})
	result, err := c.answer(context.Background(), "电视方案怎么选", nil, nil, Input{Spoken: true, Native: true, Propose: true})
	if err != nil || n != 2 || !strings.Contains(result.Source, "自动深入") {
		t.Fatal(err, result)
	}
}
func TestLocalReadingIsNotConversationText(t *testing.T) {
	ctx := context.Background()
	b := new(Book)
	rpc := `{"choices":[{"message":{"tool_calls":[{"id":"router","function":{"name":"read_router","arguments":"{\"action\":\"router_memory\"}"}}]}}]}`
	c := fake(t, []string{rpc})
	r, err := b.run(ctx, Input{Text: "主路由可用内存", Memory: true, Native: true}, c)
	if err != nil || !strings.Contains(r.Source, "主路由数据不可用") {
		t.Fatal("expected missing snapshot", err)
	}
	last := b.Topics[0].Turns[0]
	if last.Device != "router" || last.A != "" {
		t.Fatal("reading leaked")
	}
	c.transport = mock(func(r *http.Request) (*http.Response, error) {
		body, _ := io.ReadAll(r.Body)
		if !strings.Contains(string(body), "上一轮查询对象是家中主路由") || strings.Contains(string(body), "主路由可用内存") || strings.Contains(string(body), "已省略") {
			t.Fatal("invalid prior context")
		}
		return &http.Response{StatusCode: 200, Body: io.NopCloser(strings.NewReader(`{"choices":[{"message":{"content":"测试"}}]}`))}, nil
	})
	if _, err = b.run(ctx, Input{Text: "那它呢", Memory: true, Native: true}, c); err != nil {
		t.Fatal(err)
	}
}

func TestGuard(t *testing.T) {
	b := new(Book)
	ctx := context.Background()
	if _, err := b.run(ctx, Input{Text: "请记住我的密码", Memory: true}, fake(t, nil)); err == nil || len(b.Notes) > 0 {
		t.Fatal("secret stored")
	}
	const reply = `{"choices":[{"message":{"content":"案例如下"}}]}`
	const bad = `{"choices":[{"message":{"tool_calls":[{"id":"1","function":{"name":"exec","arguments":"{}"}}]}}]}`
	for _, s := range []string{bad, reply} {
		if _, err := b.run(ctx, Input{Text: "联网查电视", Memory: true}, fake(t, []string{s})); err == nil || len(b.Topics) > 0 {
			t.Fatal("untrusted tool or search")
		}
	}
	const ok = `{"choices":[{"message":{"tool_calls":[{"id":"1","function":{"name":"speaker_status","arguments":"{}"}}]}}]}`
	r, err := b.run(ctx, Input{Text: "帮我分析小爱内存", Speaker: "麦克风开启，共享关闭，可用内存47MiB。", Memory: true}, fake(t, []string{ok, reply}))
	if err != nil || !strings.Contains(r.Answer, "47MiB") {
		t.Fatal(err, r)
	}
	raw, _ := json.Marshal(b)
	if strings.Contains(string(raw), "reasoning_content") {
		t.Fatal("thoughts stored")
	}
	if _, err = b.run(ctx, Input{Text: "新建话题 离线", Memory: false}, fake(t, nil)); err != nil || len(b.Topics) != 1 {
		t.Fatal("private")
	}
}
