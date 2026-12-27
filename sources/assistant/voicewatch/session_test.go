package main

import (
	"testing"
	"time"
)

func TestSessionGate(t *testing.T) {
	for _, status := range []int{-1, 0, 1, 2, 3, 4} {
		if quietStatus(status) != (status == 0 || status == 2 || status == 3) {
			t.Fatal(status)
		}
	}
	media := turn{Text: "来点轻音乐", Final: true}
	if settle(media, 0) != "wait" || settle(media, time.Second) != "ai" {
		t.Fatal("late music fallback")
	}
	media.Native = true
	if settle(media, 0) != "native" || settle(media, time.Second) != "native" {
		t.Fatal("duplicate dispatch")
	}
	base := turn{ID: "wake-1", Text: "天空的颜色", Final: true}
	if !fresh(base, "wake-1", time.Second) {
		t.Fatal("fresh wake rejected")
	}
	for _, r := range []turn{{ID: "wake-1", Final: false, Text: "你好"}, {ID: "wake-1", Final: true, Text: "打开灯"}, {ID: "wake-1", Final: true, Text: "数字", Native: true}, {ID: "wake-1", Final: true, Text: "我的密码"}} {
		if fresh(r, "wake-1", 0) {
			t.Fatal("native or unfinished")
		}
	}
	if fresh(base, "wrong", 0) || fresh(base, "wake-1", 41*time.Second) || fresh(base, "wake-1", -9*time.Second) {
		t.Fatal("stale")
	}
	if classify("小爱同学，回到原生小爱") != "factory" {
		t.Fatal("exit")
	}
	for _, p := range []string{"/tmp/random.mp3", "/tmp/tts/tts_foo;bar.mp3", "/tmp/tts/tts_../bar.mp3", "/tmp/tts/tts_.mp3"} {
		if speechPath.MatchString(p) {
			t.Fatal("unknown TTS path")
		}
	}
}
