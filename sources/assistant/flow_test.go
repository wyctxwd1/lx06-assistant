package main

import (
	"context"
	"encoding/json"
	"io"
	"net/http"
	"strings"
	"testing"
)

func TestNoActionFromWriting(t *testing.T) {
	b := new(Book)
	c := fake(t, nil)
	count := 0
	c.transport = mock(func(r *http.Request) (*http.Response, error) {
		body, _ := io.ReadAll(r.Body)
		q := string(body)
		var payload struct{ Tools []json.RawMessage }
		if json.Unmarshal(body, &payload) != nil || len(payload.Tools) != 0 {
			t.Fatal("Content request given action tools")
		}
		if count == 1 && (!has(q, "周六吃饭") || !has(q, "改成周日")) {
			t.Fatal("lost the original")
		}
		count++
		return &http.Response{StatusCode: 200, Body: io.NopCloser(strings.NewReader(`{"choices":[{"message":{"content":"朋友，周六吃饭吗？"}}]}`))}, nil
	})
	for _, q := range []string{"帮我写一条邀请朋友周六吃饭的消息", "改成周日七点见"} {
		r, err := b.run(context.Background(), Input{Native: true, Live: true, Spoken: true, Memory: true, Text: q}, c)
		if err != nil || r.Answer == "" || r.Operation != nil {
			t.Fatal(err, r)
		}
	}
	if !composing("把日期改成明天", []Turn{{Q: "写一条消息", Interrupted: true}}) {
		t.Fatal("interrupted draft")
	}
	if composing("帮我放音乐", b.Topics[0].Turns) {
		t.Fatal("did not switch intention")
	}
}

func TestSourceBoundaries(t *testing.T) {
	var refs []Annotation
	for _, s := range []string{"not a url", "file:///secret", "https://router.local/", "https://127.0.0.1/", "https://user@example.net/", "https://[::1]/", "https://demo.test/path", "https://example.com:999/", "https://example.org/1", "https://example.org/2", "https://docs.example.com/a#b"} {
		var a Annotation
		a.Cite.URL = s
		refs = append(refs, a)
	}
	hosts, links := publicSources(refs)
	if len(links) != 2 || links[0] != "https://example.org/1" || hosts[1] != "docs.example.com" {
		t.Fatal(hosts, links)
	}
	for _, line := range []string{"一句结果。[1]\nHome Assistant 官方文档入口：https://example.org", "一句结果。\n参考链接： https://example.org", "一句结果。\n官网："} {
		if speakable(line, true) != "一句结果。" {
			t.Fatalf("%q", speakable(line, true))
		}
	}
	if speakable("可读[这段](https://example.org)内容", true) != "可读这段内容" {
		t.Fatal("lost link caption")
	}
}

func TestUseOnlyTheRecommendedTrack(t *testing.T) {
	prior := []Turn{{Tracks: trackNames("可以听《第一段》和《第二段》。")}}
	if trackReference("那就第二首", prior) != "第二段" || trackReference("第1首", prior) != "第一段" {
		t.Fatal("wrong title")
	}
	for _, q := range []string{"第三首", "放刚才那首", "猜一个", "给我一个介绍"} {
		if trackReference(q, prior) != "" {
			t.Fatal("ambiguous", q)
		}
	}
	if len(trackNames("《https://fake/》《播放新闻》《打开卧室灯》《小爱同学》")) != 0 {
		t.Fatal("unsafe title")
	}
	if trackReference("就它", []Turn{{Device: "speaker", Tracks: []string{"X"}}}) != "" {
		t.Fatal("private state")
	}
}
func TestShortReplyAfterInterruption(t *testing.T) {
	c := fake(t, nil)
	c.transport = mock(func(r *http.Request) (*http.Response, error) {
		body, _ := io.ReadAll(r.Body)
		q := string(body)
		if !strings.Contains(q, "被打断") || !strings.Contains(q, "介绍苏州") || !strings.Contains(q, "换成杭州") {
			t.Fatal("correction was dropped")
		}
		if strings.Contains(q, "sampleFromLocal") {
			t.Fatal("private device state was included")
		}
		return &http.Response{StatusCode: 200, Body: io.NopCloser(strings.NewReader(`{"choices":[{"message":{"content":"杭州。"}}]}`))}, nil
	})
	_, err := c.answer(context.Background(), "换成杭州", []Turn{{Device: "speaker", A: "sampleFromLocal"}, {Q: "介绍苏州", A: "苏州", Interrupted: true}}, nil, Input{Native: true, Spoken: true, Live: true})
	if err != nil {
		t.Fatal(err)
	}
}
func TestPrivacyInEmotionalSearch(t *testing.T) {
	for _, q := range []string{"今天和同事吵架了", "我就是想吐槽一下", "我家里的事情", "我感到委屈"} {
		if !privateQuery(q) {
			t.Fatal(q)
		}
	}
}
