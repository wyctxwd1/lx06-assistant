package main

import (
	"context"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

func TestLightOwnership(t *testing.T) {
	if !releaseLight("d", "start", "", turn{}) || !releaseLight("d", "start", "start", turn{ID: "d"}) {
		t.Fatal("own indicator")
	}
	if releaseLight("d", "start", "next", turn{}) || releaseLight("d", "start", "", turn{ID: "next"}) || releaseLight("d", "start", "start", turn{Native: true}) {
		t.Fatal("another session")
	}
}

func TestFirstUtteranceStatus(t *testing.T) {
	for _, q := range []string{"客厅的灯开着吗", "现在电视是不是关了", "空调现在多少度", "查一下电视的状态", "这台音箱有几个闹钟", "现在米家能控制哪些设备"} {
		if classify(q) != "ai" {
			t.Fatal(q)
		}
		if settle(turn{Text: q, Native: true, Final: true, Finished: true}, time.Second) != "native" {
			t.Fatal("firmware already acted")
		}
	}
	v := turn{Text: "想听点轻音乐", Final: true, Speech: "x", Finished: true}
	if settle(v, 10*time.Millisecond) != "ai" {
		t.Fatal("waiting after Dialog.Finish")
	}
}

func TestSilentSynthesisOnLX06(t *testing.T) {
	if os.Getenv("LX06_SILENT_TEST") != "1" {
		t.Skip("manual device-only integration test")
	}
	if !strings.HasPrefix(folderName(), "lx06-voice.") || !allowed() || !playerSafe() || !noDecoder() {
		t.Fatal("not idle")
	}
	dir := filepath.Join("/tmp", folderName())
	for i, phrase := range []string{interview, "我们把话题换成上海。武康路两侧的老房子各有来历，等天色暗下来，坐轮渡去看看浦江两岸的灯光。"} {
		before := time.Now()
		ctx, cancel := context.WithTimeout(context.Background(), 24*time.Second)
		var n, sz int
		first := int64(-1)
		p := playback{synth: localSynthesis, remove: os.Remove, render: func(ctx context.Context, u *utterance, f string, started func()) error {
			fi, e := os.Lstat(f)
			if e != nil || fi.Size() == 0 || !fi.Mode().IsRegular() || filepath.Dir(f) != dir || !strings.HasPrefix(filepath.Base(f), "voice-") {
				return errSynth
			}
			if first < 0 {
				first = time.Since(before).Milliseconds()
			}
			n++
			sz += int(fi.Size())
			started()
			// No decoder, recorder, LED, WASAPI/ALSA or household calls are made.
			if i == 1 {
				cancel()
			} else {
				time.Sleep(60 * time.Millisecond)
			}
			return ctx.Err()
		}}
		err := p.run(ctx, control{N: i + 1, Text: phrase}, new(utterance), func(message) {})
		cancel()
		if i == 0 && (err != nil || n != len(parts(phrase))) || i == 1 && (err == nil || n != 1) {
			t.Fatalf("unexpected pipeline result %d %v", n, err)
		}
		files, e := filepath.Glob(filepath.Join(dir, "voice-*.mp3"))
		if e != nil || len(files) != 0 {
			t.Fatal("temporary clips")
		}
		t.Logf("case %d clips %d bytes %d first_ms %d wall_ms %d leftover %d", i, n, sz, first, time.Since(before).Milliseconds(), len(files))
	}
}
