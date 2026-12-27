package main

// One reply owns one decoder. Synthesize a small complete sentence first,
// then keep at most one more file in flight. No audio from a cancelled
// generation may be played by the next one.
import (
	"context"
	"errors"
	"lx06.home/assistant/spoken"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"time"
)

func parts(text string) []string { return spoken.Parts(text) }

type playback struct {
	synth  func(context.Context, string) (string, error)
	render func(context.Context, *utterance, string, func()) error
	remove func(string) error
}

var errBusy = errors.New("unavailable")
var errSynth = errors.New("synthesis")
var errPlayer = errors.New("playback")

// Only one synthesis in the speaker process, including overlap between
// the cancelling turn and its replacement. A cancelled call still drains
// its reply to learn and delete the path the firmware allocated.
var synthSlot = make(chan struct{}, 1)

func localSynthesis(ctx context.Context, text string) (string, error) {
	select {
	case synthSlot <- struct{}{}:
	case <-ctx.Done():
		return "", ctx.Err()
	}
	defer func() { <-synthSlot }()
	if ctx.Err() != nil {
		return "", ctx.Err()
	}
	if !allowed() {
		return "", errBusy
	}
	f, err := speakFile(text)
	if err != nil {
		return "", err
	}
	if ctx.Err() != nil {
		os.Remove(f)
		return "", ctx.Err()
	}
	// The firmware can reuse file names. Move only the validated result
	// into our own per-launch directory before allowing the next request.
	exe, err := os.Executable()
	if err != nil {
		os.Remove(f)
		return "", err
	}
	dir := filepath.Dir(exe)
	if filepath.Dir(dir) != "/tmp" || !strings.HasPrefix(filepath.Base(dir), "lx06-voice.") {
		os.Remove(f)
		return "", errSynth
	}
	name, err := os.CreateTemp(dir, "voice-*.mp3")
	if err != nil {
		os.Remove(f)
		return "", err
	}
	name.Close()
	if err = os.Rename(f, name.Name()); err != nil {
		os.Remove(name.Name())
		os.Remove(f)
		return "", err
	}
	return name.Name(), nil
}

// Reap a cancelled decoder before launching its replacement. Cancellation
// signals a child asynchronously; it does not wait for the ALSA device.
var decoderSlot = make(chan struct{}, 1)

func playPart(ctx context.Context, u *utterance, f string, started func()) error {
	select {
	case decoderSlot <- struct{}{}:
		defer func() { <-decoderSlot }()
	case <-ctx.Done():
		return ctx.Err()
	}
	if ctx.Err() != nil {
		return ctx.Err()
	}
	child, cancel := context.WithCancel(ctx)
	defer cancel()
	cmd := exec.CommandContext(child, "/usr/bin/miplayer", "-f", f)
	if u.start(child, cmd) != nil {
		return errPlayer
	}
	go u.limitPlayback(child, cancel, 40*time.Second)
	started()
	err := cmd.Wait()
	u.detach()
	cancel()
	if err != nil {
		return errPlayer
	}
	return nil
}
func (p playback) run(ctx context.Context, req control, u *utterance, emit func(message)) error {
	type clip struct {
		path string
		err  error
	}
	ctx, cancel := context.WithCancel(ctx)
	files := make(chan clip)
	finished := make(chan struct{})
	sentences := parts(req.Text)
	go func() {
		defer close(finished)
		defer close(files)
		for _, text := range sentences {
			if ctx.Err() != nil {
				return
			}
			f, err := p.synth(ctx, text)
			select {
			case files <- clip{f, err}:
			case <-ctx.Done():
				if f != "" {
					p.remove(f)
				}
				return
			}
			if err != nil {
				return
			}
		}
	}()
	defer func() { cancel(); <-finished }()
	chars := 0
	for i := range sentences {
		var file clip
		select {
		case <-ctx.Done():
			return ctx.Err()
		case part, ok := <-files:
			if !ok {
				return errSynth
			}
			file = part
		}
		if file.err != nil || file.path == "" {
			if file.path != "" {
				p.remove(file.path)
			}
			if errors.Is(file.err, errBusy) {
				return errBusy
			}
			return errSynth
		}
		if ctx.Err() != nil {
			p.remove(file.path)
			return ctx.Err()
		}
		err := p.render(ctx, u, file.path, func() {
			kind := "playing"
			if i != 0 {
				kind = "part"
			}
			emit(message{Kind: kind, N: req.N, Chars: chars})
		})
		p.remove(file.path)
		if err != nil {
			return err
		}
		chars += len([]rune(sentences[i]))
	}
	return ctx.Err()
}
func play(ctx context.Context, req control, events chan<- message, u *utterance, id, w string, cache *prepared) {
	emit := func(m message) {
		select {
		case events <- m:
		case <-ctx.Done():
		}
	}
	p := playback{synth: cache.use(req.N, localSynthesis), render: func(c context.Context, u *utterance, f string, started func()) error {
		if !playbackReady(c, id, w) {
			return errBusy
		}
		return playPart(c, u, f, started)
	}, remove: os.Remove}
	err := p.run(ctx, req, u, emit)
	if ctx.Err() != nil {
		return
	}
	kind := "done"
	if err != nil {
		switch {
		case errors.Is(err, errBusy):
			kind = "busy"
		case errors.Is(err, errSynth):
			kind = "tts_error"
		default:
			kind = "play_error"
		}
	}
	emit(message{Kind: kind, N: req.N})
}
