package main

// A streaming response is still one transaction. Preview data is an optional
// request for silent synthesis, never a model step, a device job or audio output.
import (
	"bufio"
	"encoding/json"
	"errors"
	"io"
	"lx06.home/assistant/spoken"
	"strings"
	"unicode/utf8"
)

var badStream = errors.New("本次回答没有收完整。")

type delta struct {
	Choices []struct {
		Index  int
		Finish string `json:"finish_reason"`
		Delta  struct {
			Role, Content string
			Calls         []struct {
				Index    *int
				ID, Type string
				Function Function
			} `json:"tool_calls"`
			Annotations []Annotation `json:"annotations"`
		}
	}
	Error json.RawMessage
}

func candidate(prefix string) string {
	if privateQuery(prefix) || sensitive.MatchString(prefix) || pendingLookup(prefix) ||
		strings.ContainsAny(prefix, "\r\n#*()（）:：[]【】{}<>/=") ||
		has(prefix, "小爱同学", "系统提示", "指令", "工具", "打断", "查一下", "我帮你", "我来", "我会", "正在", "已经", "打开", "关掉", "关闭", "收到", "执行", "待确认", "播放", "音箱", "设备", "刚才", "电视", "空调", "灯光", "提醒", "闹钟", "你说", "我家", "地址", "电话", "账号", "模型", "http") {
		return ""
	}
	ps := spoken.Parts(prefix)
	if len(ps) < 2 || utf8.RuneCountInString(ps[0]) > 34 || speakable(ps[0], false) != ps[0] {
		return ""
	}
	return ps[0]
}

func readStream(r io.Reader, preview func(string)) (Message, error) {
	var m Message
	sc := bufio.NewScanner(io.LimitReader(r, 2<<20))
	sc.Buffer(make([]byte, 8192), 128<<10)
	var text strings.Builder
	ended, checked := false, false
	runes := 0
	for sc.Scan() {
		line := strings.TrimSpace(sc.Text())
		if line == "" || strings.HasPrefix(line, ":") {
			continue
		}
		if !strings.HasPrefix(line, "data:") {
			return Message{}, badStream
		}
		value := strings.TrimSpace(strings.TrimPrefix(line, "data:"))
		if value == "[DONE]" {
			if !ended {
				return Message{}, badStream
			}
			// Drain the small trailing blank line so the HTTP connection can be reused.
			for sc.Scan() {
				if strings.TrimSpace(sc.Text()) != "" {
					return Message{}, badStream
				}
			}
			if sc.Err() != nil {
				return Message{}, badStream
			}
			m.Content = text.String()
			return m, nil
		}
		var d delta
		if json.Unmarshal([]byte(value), &d) != nil || (len(d.Error) > 0 && string(d.Error) != "null") || len(d.Choices) > 1 {
			return Message{}, badStream
		}
		if len(d.Choices) == 0 {
			continue
		}
		ch := d.Choices[0]
		if ended || ch.Index != 0 || len(ch.Delta.Annotations) != 0 || ch.Delta.Role != "" && ch.Delta.Role != "assistant" {
			return Message{}, badStream
		}
		inc := ch.Delta.Content
		runes += utf8.RuneCountInString(inc)
		if runes > 16384 {
			return Message{}, badStream
		}
		text.WriteString(inc)
		for _, v := range ch.Delta.Calls {
			if v.Index == nil || *v.Index < 0 || *v.Index > len(m.Calls) || *v.Index > 7 || v.Type != "" && v.Type != "function" {
				return Message{}, badStream
			}
			if *v.Index == len(m.Calls) {
				m.Calls = append(m.Calls, Call{})
			}
			a := &m.Calls[*v.Index]
			if v.ID != "" {
				if a.ID != "" && a.ID != v.ID {
					return Message{}, badStream
				}
				a.ID = v.ID
			}
			a.Function.Name += v.Function.Name
			a.Function.Arguments += v.Function.Arguments
			if len(a.ID) > 160 || len(a.Function.Name) > 100 || len(a.Function.Arguments) > 2400 {
				return Message{}, badStream
			}
		}
		if !checked && runes >= 44 && ch.Finish == "" && len(m.Calls) == 0 {
			checked = true
			if part := candidate(text.String()); part != "" && preview != nil {
				preview(part)
			}
		}
		switch ch.Finish {
		case "":
		case "stop", "tool_calls":
			if (len(m.Calls) > 0) != (ch.Finish == "tool_calls") {
				return Message{}, badStream
			}
			ended = true
		default:
			return Message{}, badStream
		}
	}
	return Message{}, badStream
}
