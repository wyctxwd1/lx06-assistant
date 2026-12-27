package main

// DS speech is received only via the authenticated host pipe. Never start
// a second network client or cache PCM on the speaker. Continue to use
// the stock default ALSA device with its normal soft-volume control.
import (
	"context"
	"encoding/base64"
	"encoding/binary"
	"io"
	"os/exec"
	"strconv"
	"time"
)

type voicePCM struct {
	frames   chan []byte
	count    int
	finished bool
}

func newPCM() *voicePCM { return &voicePCM{frames: make(chan []byte, 1128)} }

func (p *voicePCM) accept(c control) bool {
	if p == nil || p.finished {
		return false
	}
	switch c.Op {
	case "pcm":
		if len(c.Text) < 4 || len(c.Text) > 5120 {
			return false
		}
		b, e := base64.StdEncoding.DecodeString(c.Text)
		if e != nil || len(b) == 0 || len(b) > 3840 || len(b)%2 != 0 || p.count+len(b) > 48000*90 {
			return false
		}
		// Leave headroom for a new voice timbre even at the current device volume.
		for i := 0; i < len(b); i += 2 {
			n := int(int16(binary.LittleEndian.Uint16(b[i:]))) * 3 / 5
			binary.LittleEndian.PutUint16(b[i:], uint16(n))
		}
		select {
		case p.frames <- b:
			p.count += len(b)
			return true
		default:
			return false
		}
	case "finish":
		if c.Text != strconv.Itoa(p.count) || p.count < 3200 {
			return false
		}
		p.finished = true
		close(p.frames)
		return true
	}
	return false
}

func firstPCM(ctx context.Context, p *voicePCM) ([]byte, bool) {
	var head []byte
	wait := time.NewTimer(13 * time.Second)
	defer wait.Stop()
	for len(head) < 7680 {
		select {
		case <-ctx.Done():
			return nil, false
		case <-wait.C:
			return nil, false
		case b, ok := <-p.frames:
			if !ok {
				return head, len(head) >= 3200
			}
			head = append(head, b...)
		}
	}
	return head, true
}

func pipePCM(ctx context.Context, out io.Writer, head []byte, tail <-chan []byte) error {
	packet := head
	for {
		if ctx.Err() != nil {
			return ctx.Err()
		}
		if n, e := out.Write(packet); e != nil || n != len(packet) {
			return errPlayer
		}
		select {
		case <-ctx.Done():
			return ctx.Err()
		case next, ok := <-tail:
			if !ok {
				return nil
			}
			packet = next
		}
	}
}

func playPCM(ctx context.Context, p *voicePCM, u *utterance, device string, ready func(context.Context) bool, announce func()) error {
	if device != "default" && device != "null" {
		return errPlayer
	}
	head, ok := firstPCM(ctx, p)
	if !ok {
		return errSynth
	}
	select {
	case decoderSlot <- struct{}{}:
		defer func() { <-decoderSlot }()
	case <-ctx.Done():
		return ctx.Err()
	}
	if !ready(ctx) {
		return errBusy
	}
	child, stop := context.WithCancel(ctx)
	defer stop()
	cmd := exec.CommandContext(child, "/usr/bin/aplay", "-q", "-D", device, "-t", "raw", "-f", "S16_LE", "-c", "1", "-r", "24000", "--period-size=480", "--buffer-size=1920")
	input, e := cmd.StdinPipe()
	if e != nil {
		return errPlayer
	}
	if u.start(child, cmd) != nil {
		input.Close()
		return errPlayer
	}
	go u.limitPlayback(child, stop, 96*time.Second)
	announce()
	put := pipePCM(child, input, head, p.frames)
	input.Close()
	if put != nil {
		stop()
	}
	e = cmd.Wait()
	u.detach()
	if e != nil || put != nil {
		return errPlayer
	}
	return nil
}

func streamPlayer(ctx context.Context, n int, p *voicePCM, events chan<- message, u *utterance, id, w string) {
	emit := func(stage string) {
		select {
		case events <- message{Kind: stage, N: n}:
		case <-ctx.Done():
		}
	}
	e := playPCM(ctx, p, u, "default", func(c context.Context) bool { return playbackReady(c, id, w) }, func() { emit("playing") })
	if ctx.Err() != nil {
		return
	}
	switch e {
	case nil:
		emit("done")
	case errBusy:
		emit("busy")
	case errSynth:
		emit("tts_error")
	default:
		emit("play_error")
	}
}
