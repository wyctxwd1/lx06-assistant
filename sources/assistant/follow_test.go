package main

import (
	"context"
	"encoding/json"
	"io"
	"net/http"
	"strings"
	"testing"
)

func TestRealLookupInsteadOfLastSentence(t *testing.T) {
	const note = "（这句被打断，对方未必听到了下文。接下来优先理解对方的修正，除非要求，不续读。）"
	const prepare = `{"choices":[{"message":{"tool_calls":[{"id":"q","function":{"name":"search_public","arguments":"{\"query\":\"示例城市 地铁附近酒店\"}"}}]}}]}`
	const empty = `{"choices":[{"message":{"content":"没有来源"}}]}`
	const valid = `{"choices":[{"message":{"content":"` + note + `有两个备选。","annotations":[{"url_citation":{"url":"https://example.org/results"}}]}}]}`
	in := Input{Native: true, Spoken: true, Live: true}
	for _, q := range []string{"再找几家", "好的", "再查一下", "那附近还可以住哪儿"} {
		t.Run(q, func(t *testing.T) {
			c := fake(t, nil)
			var steps []string
			c.transport = mock(func(r *http.Request) (*http.Response, error) {
				raw, _ := io.ReadAll(r.Body)
				s := string(raw)
				if has(s, note, "除非要求，不续读") {
					t.Fatal("internal note exposed")
				}
				var request struct{ Tools []json.RawMessage }
				json.Unmarshal(raw, &request)
				answer := prepare
				if has(s, "deepseek_web_search") {
					if len(request.Tools) != 1 || has(s, "opaque", "secretContext", "speaker_action", "read_router") {
						t.Fatal("data mixed into search")
					}
					answer = empty
					if len(steps) > 0 && steps[len(steps)-1] == "search" {
						answer = valid
					}
					steps = append(steps, "search")
				} else if len(request.Tools) > 1 {
					if has(s, "\"name\":\"read_router\"") {
						t.Fatal("unrelated router offered")
					}
					answer = `{"choices":[{"message":{"content":"我这就再找几个附近的备选给你。"}}]}`
					steps = append(steps, "plan")
				} else {
					if !has(s, "地铁") || !has(s, "search_public") {
						t.Fatal("lost subject")
					}
					steps = append(steps, "prepare")
				}
				if len(steps) > 4 {
					t.Fatal("unbounded retries")
				}
				return &http.Response{StatusCode: 200, Body: io.NopCloser(strings.NewReader(answer))}, nil
			})
			result, err := c.answer(context.Background(), q, []Turn{{Q: "地铁附近有酒店吗？opaque", A: note + "要我帮你查下酒店吗？", Interrupted: true}}, []string{"secretContext"}, in)
			if err != nil || result.Answer != "有两个备选。" || len(result.Links) != 1 || !strings.HasSuffix(strings.Join(steps, ","), "prepare,search,search") {
				t.Fatal(err, steps, result)
			}
		})
	}
}
func TestNoUnexpectedFollowup(t *testing.T) {
	h := []Turn{{Q: "附近酒店", A: "要不要我查一下？"}}
	for _, s := range []string{"你先别查了", "打开电视", "主路由内存呢", "取消", "空调调高", "我的密码", "我今天心情很难受", "不用查了"} {
		if contextualLookup(s, h) {
			t.Fatal(s)
		}
	}
	if routerIntent("再看看酒店", h) || !routerIntent("看下主路由内存", nil) {
		t.Fatal("routing")
	}
	if !pendingLookup("我这就再找几个五一广场、湘江中路地铁站附近的备选给你。") || pendingLookup("要我帮你查一下吗？") {
		t.Fatal("promise")
	}
}
