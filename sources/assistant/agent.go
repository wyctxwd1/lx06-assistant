package main

import (
	"context"
	"fmt"
	"strings"
	"time"
)

// One text reasoning step. The controller on the Mac owns execution and
// returns observations as role=tool. It never hands the model an SSH shell.
type AgentStep struct {
	Playback  bool
	Preview   bool
	onPreview func(string)
	Messages  []Obj
	Tools     []Obj
	Snapshot  string
	Query     string
	Deep      bool
}
type AgentCall struct {
	ID   string `json:"id"`
	Name string `json:"name"`
	Args string `json:"args"`
}

// Reuse the text editor's grounding check. Reconstruct only user drafts,
// never treat an assistant suggestion or tool result as a commitment.
func voiceWriting(messages []Obj) (string, []Turn, bool) {
	if len(messages) == 0 || messages[len(messages)-1]["role"] != "user" {
		return "", nil, false
	}
	var h []Turn
	for i, m := range messages {
		if m["role"] != "user" {
			continue
		}
		q, _ := m["content"].(string)
		draft := composing(q, h)
		if i == len(messages)-1 {
			return q, h, draft
		}
		h = append(h, Turn{Q: q, Draft: draft})
	}
	return "", nil, false
}
func (c *Cloud) step(ctx context.Context, s *AgentStep) (Result, error) {
	if s.Query != "" {
		if s.Snapshot != "" || len(s.Messages) > 0 || len(s.Tools) > 0 {
			return Result{}, fmt.Errorf("公开查询必须独立。")
		}
		return c.publicLookup(ctx, s.Query)
	}
	if s.Snapshot != "" {
		switch s.Snapshot {
		case "router_memory", "router_disk", "router_services", "health":
			if h, ok := readHealth(c.dir); ok {
				return Result{Answer: h.report(s.Snapshot)}, nil
			}
			return Result{Answer: "没有两分钟内的路由快照，暂时无法判断。"}, nil
		}
		return Result{}, fmt.Errorf("无效的读取范围")
	}
	if len(s.Messages) == 0 || len(s.Messages) > 64 || len(s.Tools) > 64 {
		return Result{}, fmt.Errorf("请求长度异常")
	}
	s.Messages = withCalendar(s.Messages, time.Now())
	req := Obj{"model": "deepseek-flash", "messages": s.Messages, "thinking": Obj{"type": "disabled"}, "stream": false, "max_tokens": 1050}
	if s.Deep {
		req["thinking"] = Obj{"type": "enabled"}
		req["reasoning_effort"] = "high"
		req["max_tokens"] = 3000
	}
	q, prior, writing := voiceWriting(s.Messages)
	if writing {
		// Transaction-like words are content when drafting.
		if sys, ok := s.Messages[0]["content"].(string); ok && s.Messages[0]["role"] == "system" {
			s.Messages[0]["content"] = sys + "\n本句在起草或编辑文案。给出可直接用的完整正文。严格保留用户已明确的事实，不添加请客、订位、地点、接送、具体时长等。没说优惠、茶点、礼物就不写，没提供地址就不写地址。"
		}
	} else if len(s.Tools) > 0 {
		req["tools"] = s.Tools
	}
	var preview func(string)
	if s.Preview && s.onPreview != nil && !s.Deep && !writing && q != "" && !privateQuery(q) {
		preview = s.onPreview
	}
	m, e := c.planVoice(ctx, req, preview, q, s.Playback && !s.Deep && !writing)
	if e != nil {
		return Result{}, e
	}
	r := Result{Answer: speakable(dialogueText(m.Content), false)}
	if len(m.Calls) > 8 || len(m.Citations) > 0 {
		return Result{}, fmt.Errorf("工具请求异常")
	}
	for _, v := range m.Calls {
		if v.ID == "" || len(v.ID) > 160 || len(v.Function.Arguments) > 2400 || strings.TrimSpace(v.Function.Name) == "" {
			return Result{}, fmt.Errorf("无效工具")
		}
		r.Calls = append(r.Calls, AgentCall{v.ID, v.Function.Name, v.Function.Arguments})
	}
	if writing {
		if len(r.Calls) > 0 {
			return Result{}, fmt.Errorf("文案不能触发工具。")
		}
		fixed, e := c.editDraft(ctx, req, s.Messages, q, prior, r.Answer)
		if e != nil {
			return Result{}, e
		}
		r.Answer = fixed
	}
	if len(r.Calls) == 0 && r.Answer == "" {
		return Result{}, fmt.Errorf("没有收到有效回答")
	}
	return r, nil
}

// Only attach time metadata to the current user turn. The locale is fixed;
// the device never sends a city, account identifier, or location coordinates.
func withCalendar(messages []Obj, now time.Time) []Obj {
	at := len(messages) - 1
	for at >= 0 && messages[at]["role"] != "user" {
		at--
	}
	if at < 0 {
		return messages
	}
	reminder := now.Format("2006-01-02") + ",星期" + string([]rune("日一二三四五六")[now.Weekday()]) + ",,App,中文"
	out := make([]Obj, 0, len(messages)+1)
	out = append(out, messages[:at]...)
	out = append(out, Obj{"role": "latest_reminder", "content": reminder})
	out = append(out, messages[at:]...)
	return out
}
