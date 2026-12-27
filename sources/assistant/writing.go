package main

import (
	"context"
	"fmt"
	"regexp"
	"strings"
)

// A quoted draft is not evidence that the user promised to do something.
// Check especially costly first-person commitments against the request and
// preceding user edits, not against the assistant's own previous guesses.
var commitments = []*regexp.Regexp{
	regexp.MustCompile(`茶点|茶歇|赠品|免费赠送|伴手礼|备有茶|抽奖|有礼品|入场礼|提供餐|返现|地址在店内`),
	regexp.MustCompile(`我家|我们家|我这儿|我这里|我那儿|家里聚|家里吃|家里做`),
	regexp.MustCompile(`下厨|我来做饭|我做饭|我做菜|我掌勺|露一手|我来做菜|我来准备饭菜|亲自做饭|做几道菜`),
	regexp.MustCompile(`我请(?:客|[。！!，,]|$)|我来请|我买单|我报销|我付钱|我来买单|我来付|我来出钱|费用我出|我承担费用`),
	regexp.MustCompile(`我来订|我订好了|我预订|已经订|我先订|我订位|我去订|订好位子|订好位置|订了包间`),
	regexp.MustCompile(`我去接|我来接|我接你|我来开车|我开车来|我开车去|我去送`),
}

func ungrounded(q string, h []Turn, a string) bool {
	if has(q, "小说", "虚构", "故事", "想象", "剧本", "创作", "随便编", "自由发挥") {
		return false
	}
	user := q
	for i := len(h) - 1; i >= 0 && (h[i].Draft || h[i].Interrupted); i-- {
		user += "\n" + h[i].Q
	}
	// A draft cannot silently move a concrete date to a different day.
	for _, group := range [][]string{{"今天", "今晚", "今早", "今夜", "今日"}, {"明天", "明晚", "明早", "明日", "明夜"}, {"后天"}} {
		if has(a, group...) && !has(user, group...) {
			return true
		}
	}
	for _, pattern := range commitments {
		if pattern.MatchString(a) && !pattern.MatchString(user) {
			return true
		}
	}
	return false
}
func (c *Cloud) editDraft(ctx context.Context, req Obj, msgs []Obj, q string, h []Turn, text string) (string, error) {
	if !ungrounded(q, h, text) {
		return text, nil
	}
	// One non-tool repair, never a device action. No new recipients or facts.
	ask := Obj{"model": req["model"], "thinking": Obj{"type": "disabled"}, "max_tokens": 1000,
		"messages": append(msgs, Obj{"role": "assistant", "content": text}, Obj{"role": "user", "content": "只保留我明确说过的事实。上一稿擅自追加了地点、分工或承诺。把所有我没提到的细节都删掉，直接给最简洁的可发正文，不要解释、道歉，不空出待填项。"})}
	next, err := c.post(ctx, ask)
	if err != nil || len(next.Calls) != 0 || len(next.Citations) != 0 || strings.TrimSpace(next.Content) == "" || ungrounded(q, h, next.Content) {
		return "", fmt.Errorf("文案里还有我没法确认的安排。")
	}
	return speakable(next.Content, false), nil
}
