package main

// A user's interruption can be a request to leave the floor open or to
// unpause the current player. Both are local and reversible. A small
// independent decision prevents the conversational model from saying "I'll
// wait" out loud, or regenerating the text instead of resuming a decoder.
// No decoding of device parameters or arbitrary actions is possible here.
import (
	"context"
	"strings"
	"time"
	"unicode/utf8"
)

const floorPrompt = "你是暂停中的播放器。只判断用户此刻要你干什么，输出唯一一个字母。W 用户让你暂时等他，催你先别说，等他允许再讲，或听他讲完。R 用户现在只想让你接着原稿继续讲，或者说可以继续了。D 其他任何话，包括提问、修改要求、要你放慢速度、另外办事、他说起别人、倾诉、结束。不确定用D。只看用户本句，不执行任何操作。"

// Only an eligible first model step with a paused player advertises the
// pair. Never manufacture a permission absent from the registry.
func separatePlayer(tools []Obj) ([]Obj, bool) {
	var resume, wait bool
	normal := make([]Obj, 0, len(tools))
	for _, tool := range tools {
		f, _ := tool["function"].(Obj)
		if tool["type"] == "function" {
			switch f["name"] {
			case "resume_answer":
				resume = true
				continue
			case "wait_for_speaker":
				wait = true
				continue
			}
		}
		normal = append(normal, tool)
	}
	if !resume || !wait {
		return tools, false
	}
	return normal, true
}

func (c *Cloud) playerChoice(ctx context.Context, q string) string {
	// Only the current interruption. No transcript, observations or tools.
	m, err := c.post(ctx, Obj{"model": "deepseek-flash", "stream": false,
		"thinking": Obj{"type": "disabled"}, "max_tokens": 4,
		"messages": []Obj{{"role": "system", "content": floorPrompt}, {"role": "user", "content": q}},
	})
	if err != nil || ctx.Err() != nil || len(m.Calls) > 0 || len(m.Citations) > 0 {
		return ""
	}
	switch strings.TrimSpace(m.Content) {
	case "W":
		return "wait_for_speaker"
	case "R":
		return "resume_answer"
	default:
		return ""
	}
}

// Start planning immediately, without allowing an effect or any speech to
// escape. Cancellation stops only the in-flight plan. Only the owner in the
// host can send a command to a physical player after validating a result.
func (c *Cloud) planVoice(ctx context.Context, payload Obj, preview func(string), q string, eligible bool) (Message, error) {
	if !eligible || q == "" || utf8.RuneCountInString(q) > 90 || privateQuery(q) {
		return c.deliver(ctx, payload, preview)
	}
	tools, _ := payload["tools"].([]Obj)
	remaining, ok := separatePlayer(tools)
	if !ok {
		return c.deliver(ctx, payload, preview)
	}
	if len(remaining) == 0 {
		delete(payload, "tools")
	} else {
		payload["tools"] = remaining
	}
	plan, stop := context.WithCancel(ctx)
	defer stop()
	ready := make(chan struct{})
	var choice string
	go func() {
		defer close(ready)
		deadline, clear := context.WithTimeout(plan, 950*time.Millisecond)
		defer clear()
		choice = c.playerChoice(deadline, q)
		if choice != "" {
			stop()
		}
	}()
	var send func(string)
	if preview != nil {
		send = func(part string) {
			<-ready
			if choice == "" && ctx.Err() == nil {
				preview(part)
			}
		}
	}
	m, err := c.deliver(plan, payload, send)
	<-ready
	if ctx.Err() != nil {
		return Message{}, ctx.Err()
	}
	if choice != "" {
		return Message{Calls: []Call{{ID: "player-choice", Function: Function{Name: choice, Arguments: "{}"}}}}, nil
	}
	return m, err
}
