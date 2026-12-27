package main

import (
	"context"
	"os"
	"path/filepath"
	"sync"
	"testing"
	"time"
)

func TestClaimOrDiscardSilentClip(t *testing.T) {
	for _, action := range []string{"use", "unclaimed", "mismatch", "old", "cancelled", "error"} {
		t.Run(action, func(t *testing.T) {
			ctx, cancel := context.WithTimeout(context.Background(), 2*time.Second)
			defer cancel()
			var wg sync.WaitGroup
			created := make(chan struct{})
			var removed int
			want := control{N: 7, Text: "苏州有许多园林。"}
			p := prepare(ctx, want, &wg, func(context.Context, string) (string, error) {
				close(created)
				if action == "error" {
					return "candidate", errSynth
				}
				return "candidate", nil
			}, func(path string) error { removed++; return nil })
			<-created
			n := 7
			text := want.Text
			if action == "old" {
				n++
			}
			if action == "mismatch" {
				text = "南京城墙。"
			}
			used := false
			serve := p.use(n, func(context.Context, string) (string, error) { return "normal", nil })
			if action == "cancelled" {
				cancel()
			}
			if action != "unclaimed" {
				path, e := serve(ctx, text)
				used = path == "candidate"
				if action == "cancelled" && e == nil || action != "cancelled" && e != nil {
					t.Fatal(e)
				}
				if action == "use" {
					second, _ := serve(ctx, text)
					if second != "normal" {
						t.Fatal("reused temporary file")
					}
				}
			}
			p.drop()
			wg.Wait()
			if used != (action == "use") || removed != 0 && used || !used && removed != 1 {
				t.Fatal(removed, used)
			}
		})
	}
}

// Explicit opt-in. Render is a stat-only function. No recording, speaker
// playback or actions. The only inputs are fixed fictional test sentences.
func TestSilentPrepareOnLX06(t *testing.T) {
	if os.Getenv("LX06_SILENT_TEST") != "1" {
		t.Skip("manual silent check")
	}
	if !allowed() || !playerSafe() || !noDecoder() {
		t.Fatal("not idle")
	}
	dir := filepath.Join("/tmp", folderName())
	if filepath.Dir(dir) != "/tmp" || len(folderName()) < 12 {
		t.Fatal("dir")
	}
	ctx, cancel := context.WithTimeout(context.Background(), 20*time.Second)
	defer cancel()
	const s = "南京是一座历史悠久的城市。"
	for i := 0; i < 2; i++ {
		var wg sync.WaitGroup
		origin := time.Now()
		var cache *prepared
		if i == 1 {
			cache = prepareLocal(ctx, control{N: 1, Text: s}, &wg)
			time.Sleep(530 * time.Millisecond)
		}
		at := time.Now()
		file, e := cache.use(1, localSynthesis)(ctx, s)
		wait := time.Since(at)
		cache.drop()
		wg.Wait()
		if e != nil || filepath.Dir(file) != dir {
			t.Fatal("unexpected pipeline")
		}
		st, e := os.Lstat(file)
		if e != nil || !st.Mode().IsRegular() || st.Size() == 0 {
			t.Fatal("temporary clips")
		}
		if os.Remove(file) != nil {
			t.Fatal("temporary clips")
		}
		t.Logf("clips=1 prepared=%t wait_ms=%d total_ms=%d", i == 1, wait.Milliseconds(), time.Since(origin).Milliseconds())
	}
}
