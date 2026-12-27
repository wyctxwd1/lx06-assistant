package main

import (
	"context"
	"testing"
)

func TestWrittenPromises(t *testing.T) {
	bad := `{"choices":[{"message":{"content":"周六到我家，我下厨请大家。"}}]}`
	good := `{"choices":[{"message":{"content":"周六晚上一起聚餐，有空吗？"}}]}`
	q := "帮我写一条周六晚上的聚餐邀请"
	c := fake(t, []string{bad, good})
	b := new(Book)
	r, e := b.run(context.Background(), Input{Text: q, Native: true, Memory: true, Live: true, Spoken: true}, c)
	if e != nil || r.Answer != "周六晚上一起聚餐，有空吗？" || b.Topics[0].Turns[0].A != r.Answer {
		t.Fatal(r, e)
	}
	if !ungrounded("改成周日", []Turn{{Q: q, Draft: true, A: "我去接你"}}, "周日我去接你") {
		t.Fatal("model self-authorized")
	}
	if ungrounded("改成周日", []Turn{{Q: "邀请他们周六来我家，我下厨", Draft: true}}, "周日来我家，我下厨") {
		t.Fatal("lost actual instructions")
	}
	if ungrounded("写个虚构的故事", nil, "我开车去接小王，今晚我来订餐厅。") {
		t.Fatal("fiction")
	}
	c = fake(t, []string{bad, bad})
	if _, e = new(Book).run(context.Background(), Input{Text: q, Native: true}, c); e == nil {
		t.Fatal("sent unconfirmed draft")
	}
}
