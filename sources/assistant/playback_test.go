package main

import (
	"context"
	"encoding/json"
	"io"
	"net/http"
	"strings"
	"sync/atomic"
	"testing"
	"time"
)

func floorTools() []Obj {
	t := []Obj{}
	for _, name := range []string{"resume_answer", "wait_for_speaker", "home_switch"} {
		t = append(t, Obj{"type": "function", "function": Obj{"name": name}})
	}
	return t
}
func floorStub(t *testing.T, fn func(*http.Request, bool) (*http.Response, error)) *Cloud {
	t.Helper()
	c := fake(t, nil)
	c.transport = mock(func(r *http.Request) (*http.Response, error) {
		body, _ := io.ReadAll(r.Body)
		b := string(body)
		small := strings.Contains(b, "\"max_tokens\":4,")
		if small {
			var x struct{ Messages []Obj }
			if json.Unmarshal(body, &x) != nil || len(x.Messages) != 2 || x.Messages[0]["content"] != floorPrompt || x.Messages[1]["content"] != "稍等一下我去喝水" || strings.Contains(b, "tools") || strings.Contains(b, "PRIVATE_HISTORY") {
				t.Error("decision received more than the latest turn")
			}
		}
		return fn(r, small)
	})
	return c
}
func floorJSON(v string) *http.Response {
	d, _ := json.Marshal(Obj{"choices": []Obj{{"message": Obj{"content": v}, "finish_reason": "stop"}}})
	return mockHTTP("application/json", d)
}
func activePause() *AgentStep {
	return &AgentStep{Playback: true, Tools: floorTools(), Messages: []Obj{
		{"role": "system", "content": "PRIVATE_HISTORY"},
		{"role": "assistant", "content": "PRIVATE_HISTORY"},
		{"role": "user", "content": "稍等一下我去喝水"},
	}}
}
func TestPlayerChoiceNeverReleasesAProvisionalSentenceOrDevice(t *testing.T) {
	for _, v := range []struct{ code, tool string }{{"W", "wait_for_speaker"}, {"R", "resume_answer"}} {
		t.Run(v.code, func(t *testing.T) {
			text := "这里有美丽的园林和河边小路。" + strings.Repeat("过桥就能看见青石板路。", 5)
			stream := data(Obj{"content": text}, "") + data(Obj{}, "stop") + doneLine
			m := activePause()
			m.Preview = true
			m.onPreview = func(s string) { t.Error("speculative preview escaped") }
			ready := make(chan struct{})
			c := floorStub(t, func(r *http.Request, small bool) (*http.Response, error) {
				if small {
					select {
					case <-ready:
					case <-r.Context().Done():
						return nil, r.Context().Err()
					}
					time.Sleep(3 * time.Millisecond)
					return floorJSON(v.code), nil
				}
				close(ready)
				return mockHTTP("text/event-stream", []byte(stream)), nil
			})
			result, e := c.step(context.Background(), m)
			if e != nil || result.Answer != "" || len(result.Calls) != 1 || result.Calls[0].Name != v.tool || result.Calls[0].Args != "{}" {
				t.Errorf("unexpected result %#v err %v", result, e)
			}
		})
	}
}
func TestPlayerCancelsInFlightPlan(t *testing.T) {
	ready := make(chan struct{})
	c := floorStub(t, func(r *http.Request, small bool) (*http.Response, error) {
		if small {
			select {
			case <-ready:
				return floorJSON("W"), nil
			case <-r.Context().Done():
				return nil, r.Context().Err()
			}
		}
		close(ready)
		<-r.Context().Done()
		return nil, r.Context().Err()
	})
	ctx, cancel := context.WithTimeout(context.Background(), 2*time.Second)
	defer cancel()
	result, err := c.step(ctx, activePause())
	if err != nil || len(result.Calls) != 1 || result.Calls[0].Name != "wait_for_speaker" {
		t.Fatalf("early cancellation: %v, %v", result, err)
	}
}
func TestPlayerChoiceFallsBackWithoutCreatingToolPermissions(t *testing.T) {
	for _, v := range []string{"D", "R and switch", "home_switch", "tool", "unavailable"} {
		c := floorStub(t, func(r *http.Request, small bool) (*http.Response, error) {
			if small {
				if v == "unavailable" {
					return nil, io.EOF
				}
				if v == "tool" {
					return mockHTTP("application/json", []byte(`{"choices":[{"message":{"content":"R","tool_calls":[{"id":"bad","function":{"name":"home_switch","arguments":"{}"}}]}}]}`)), nil
				}
				return floorJSON(v), nil
			}
			return floorJSON("新内容。"), nil
		})
		res, err := c.step(context.Background(), activePause())
		if err != nil || res.Answer != "新内容。" || len(res.Calls) != 0 {
			t.Fatalf("fallback %#v %v", res, err)
		}
	}
}
func TestPlayerNotAvailableForOtherRequests(t *testing.T) {
	for _, sample := range []string{"absent", "off", "private", "writing", "long", "deep"} {
		var calls atomic.Int32
		c := floorStub(t, func(r *http.Request, small bool) (*http.Response, error) {
			calls.Add(1)
			if small {
				t.Error("unexpected player decision")
			}
			return floorJSON("这里风景很美。"), nil
		})
		m := activePause()
		switch sample {
		case "off":
			m.Playback = false
		case "absent":
			m.Tools = m.Tools[1:]
		case "private":
			m.Messages[2]["content"] = "我今天有点伤心"
		case "writing":
			m.Messages[2]["content"] = "帮我写一条宣传文案"
		case "long":
			m.Messages[2]["content"] = strings.Repeat("一", 91)
		case "deep":
			m.Deep = true
		}
		res, err := c.step(context.Background(), m)
		if err != nil || len(res.Calls) > 0 || calls.Load() != 1 {
			t.Errorf("%s: %v %v", sample, res, err)
		}
	}
}
func TestPlayerSupersededWhileWaiting(t *testing.T) {
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	var active atomic.Int32
	c := floorStub(t, func(r *http.Request, small bool) (*http.Response, error) {
		if active.Add(1) == 2 {
			cancel()
		}
		<-r.Context().Done()
		return nil, r.Context().Err()
	})
	res, err := c.step(ctx, activePause())
	if err == nil || res.Answer != "" || len(res.Calls) != 0 {
		t.Fatal("cancelled playback got a result")
	}
}
