package main

import (
	"context"
	"os"
	"sync"
	"time"
)

// A single speculative, silent file. The producer owns the file until
// the exact-matching consumer gets it through this unbuffered channel.
// No media command, playback, LED or recording permissions live here.
type prepared struct {
	n      int
	text   string
	files  chan string
	cancel context.CancelFunc
}

func prepare(ctx context.Context, wanted control, pending *sync.WaitGroup, synth func(context.Context, string) (string, error), remove func(string) error) *prepared {
	ctx, cancel := context.WithTimeout(ctx, 7*time.Second)
	p := &prepared{wanted.N, wanted.Text, make(chan string), cancel}
	pending.Add(1)
	go func() {
		defer pending.Done()
		defer cancel()
		defer close(p.files)
		f, e := synth(ctx, p.text)
		if f == "" {
			return
		}
		if e == nil && ctx.Err() == nil {
			select {
			case p.files <- f:
				return
			case <-ctx.Done():
			}
		}
		remove(f)
	}()
	return p
}

func (p *prepared) drop() {
	if p != nil {
		p.cancel()
	}
}
func (p *prepared) use(n int, fallback func(context.Context, string) (string, error)) func(context.Context, string) (string, error) {
	if p == nil {
		return fallback
	}
	used := false
	return func(ctx context.Context, s string) (string, error) {
		if !used {
			used = true
			defer p.drop()
			if p.n == n && p.text == s && ctx.Err() == nil {
				select {
				case <-ctx.Done():
					return "", ctx.Err()
				case f, ok := <-p.files:
					if ok {
						return f, nil
					}
				}
			}
			p.drop()
		}
		if ctx.Err() != nil {
			return "", ctx.Err()
		}
		return fallback(ctx, s)
	}
}
func prepareLocal(ctx context.Context, c control, pending *sync.WaitGroup) *prepared {
	return prepare(ctx, c, pending, localSynthesis, os.Remove)
}
