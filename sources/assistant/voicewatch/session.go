package main

// Single foreground conversation. Input/output are the private SSH pipes.
// No listener, credentials, settings writes, recording files or command runner.
import (
	"bufio"
	"context"
	"encoding/binary"
	"encoding/json"
	"errors"
	"io"
	"os"
	"os/exec"
	"os/signal"
	"path/filepath"
	"regexp"
	"strings"
	"sync"
	"syscall"
	"time"
)

const packetSize = 320 * 8 * 2
const wakeFile = "/tmp/mico_aivs_lab/event.log"

var validID = regexp.MustCompile("^[a-zA-Z0-9_-]{1,128}$")
var speechPath = regexp.MustCompile("^/tmp/tts/tts_[[:alnum:]_]+[.]mp3$")

type control struct {
	Sums bool   `json:"sums,omitempty"`
	Op   string `json:"op"`
	N    int    `json:"n"`
	Text string `json:"text"`
}
type message struct {
	Kind     string `json:"kind"`
	N        int    `json:"n,omitempty"`
	Wake     string `json:"wake,omitempty"`
	Chars    int    `json:"chars,omitempty"`
	Input    bool   `json:"input,omitempty"`
	PCM      bool   `json:"pcm,omitempty"`
	Prepare  bool   `json:"prepare,omitempty"`
	Transfer bool   `json:"transfer,omitempty"`
}

func wake() string {
	f, e := os.Open(wakeFile)
	if e != nil {
		return ""
	}
	defer f.Close()
	var id string
	s := bufio.NewScanner(io.LimitReader(f, 65536))
	for s.Scan() {
		var ev event
		if json.Unmarshal(s.Bytes(), &ev) == nil && ev.Header.Namespace == "SpeechWakeup" && ev.Header.Name == "Wakeup" {
			id = ev.Header.ID
		}
	}
	return id
}

func fresh(t turn, id string, age time.Duration) bool {
	return validID.MatchString(id) && t.ID == id && t.Final && !t.Native && classify(t.Text) == "ai" && age >= -time.Second && age < 40*time.Second
}
func canStart(id string) bool {
	info, e := os.Stat(logFile)
	if e != nil || !fresh(read(), id, time.Since(info.ModTime())) {
		return false
	}
	return true
}
func unmuted() bool          { _, e := os.Stat("/tmp/mipns/mute"); return os.IsNotExist(e) }
func quietStatus(n int) bool { return n == 0 || n == 2 || n == 3 }
func light(op string) bool {
	ctx, cancel := context.WithTimeout(context.Background(), time.Second)
	defer cancel()
	return exec.CommandContext(ctx, "/bin/ubus", "-t", "1", "call", "led", op, `{"L":2}`).Run() == nil
}
func indicator() bool {
	var state struct{ Info *string }
	return json.Unmarshal(command("/bin/ubus", "-t", "1", "call", "led", "status"), &state) == nil && state.Info != nil && *state.Info == "" && light("show")
}

func speakFile(text string) (string, error) {
	if strings.TrimSpace(text) == "" || len([]rune(text)) > 320 {
		return "", errors.New("text")
	}
	b, _ := json.Marshal(map[string]any{"text": text, "save": 1, "play": 0})
	ctx, cancel := context.WithTimeout(context.Background(), 13*time.Second)
	defer cancel()
	out, e := exec.CommandContext(ctx, "/bin/ubus", "-t", "12", "call", "mibrain", "text_to_speech", string(b)).Output()
	var r struct {
		Code *int
		Info string
	}
	var data struct{ Path string }
	if e != nil || json.Unmarshal(out, &r) != nil || r.Code == nil || *r.Code != 0 || json.Unmarshal([]byte(r.Info), &data) != nil || !speechPath.MatchString(data.Path) {
		return "", errors.New("synthesis")
	}
	f, e := os.Lstat(data.Path)
	if e != nil || !f.Mode().IsRegular() {
		return "", errors.New("invalid path")
	}
	if f.Size() == 0 || f.Size() > 2<<20 {
		os.Remove(data.Path)
		return "", errors.New("size")
	}
	return data.Path, nil
}

// A tentative interruption may just be a backchannel ("嗯"). Pause only
// this request's owned decoder, never a process discovered by name or PID.
// Cancellation of its CommandContext kills a stopped child as well.
type utterance struct {
	mu      sync.Mutex
	proc    *os.Process
	held    bool
	started time.Time
	played  time.Duration
}

func (u *utterance) hold(want bool) bool {
	u.mu.Lock()
	defer u.mu.Unlock()
	if u.held == want {
		return true
	}
	if u.proc != nil {
		sig := syscall.SIGCONT
		if want {
			sig = syscall.SIGSTOP
		}
		if err := u.proc.Signal(sig); err != nil && !errors.Is(err, os.ErrProcessDone) {
			return false
		}
	}
	if u.proc != nil {
		if want {
			u.played += time.Since(u.started)
		} else {
			u.started = time.Now()
		}
	}
	u.held = want
	return true
}
func (u *utterance) start(ctx context.Context, cmd *exec.Cmd) error {
	for {
		u.mu.Lock()
		if !u.held {
			defer u.mu.Unlock()
			if err := ctx.Err(); err != nil {
				return err
			}
			if err := cmd.Start(); err != nil {
				return err
			}
			u.proc = cmd.Process
			u.played = 0
			u.started = time.Now()
			return nil
		}
		u.mu.Unlock()
		select {
		case <-ctx.Done():
			return ctx.Err()
		case <-time.After(15 * time.Millisecond):
		}
	}
}

// Charge only actual playback. The session watchdog and parent context
// still bound a paused decoder, including when the Mac goes away.
func (u *utterance) limitPlayback(ctx context.Context, stop context.CancelFunc, budget time.Duration) {
	for {
		u.mu.Lock()
		left := budget - u.played
		if !u.held && u.proc != nil {
			left -= time.Since(u.started)
		}
		u.mu.Unlock()
		if left <= 0 {
			stop()
			return
		}
		select {
		case <-ctx.Done():
			return
		case <-time.After(left):
		}
	}
}
func (u *utterance) detach() {
	u.mu.Lock()
	defer u.mu.Unlock()
	u.proc = nil
}

// A leading zero distinguishes a fixed-size PCM packet from a JSON
// control line. Both share one writer so a control cannot split a frame.
func writePCM(w io.Writer, b []byte) bool {
	if len(b) != packetSize {
		return false
	}
	var raw [packetSize + 1]byte
	copy(raw[1:], b)
	n, e := w.Write(raw[:])
	return e == nil && n == len(raw)
}

// Both backends use only the six-mic mean and the two playback tracks'
// mean. Send exact 32-bit sums, halving SSH traffic without rounding,
// changing the acoustic profile or losing the reference channels.
func writeSums(w io.Writer, b []byte) bool {
	if len(b) != packetSize {
		return false
	}
	var frame [packetSize/2 + 1]byte
	frame[0] = 1
	for i := 0; i < len(b); i += 16 {
		at := func(n int) int32 { return int32(int16(binary.LittleEndian.Uint16(b[i+n*2:]))) }
		mono := at(0) + at(1) + at(2) + at(3) + at(4) + at(5)
		wire := at(6) + at(7)
		binary.LittleEndian.PutUint32(frame[i/2+1:], uint32(mono))
		binary.LittleEndian.PutUint32(frame[i/2+5:], uint32(wire))
	}
	n, e := w.Write(frame[:])
	return e == nil && n == len(frame)
}

func record(ctx context.Context, frames chan<- []byte) {
	defer close(frames)
	cmd := exec.CommandContext(ctx, "/usr/bin/arecord", "-q", "-t", "raw", "-D", "noop", "-f", "S16_LE", "-r", "16000", "-c", "8", "--period-size", "320", "--buffer-size", "1920", "-d", "300")
	out, e := cmd.StdoutPipe()
	if e != nil || cmd.Start() != nil {
		return
	}
	defer func() { _ = out.Close(); _ = cmd.Process.Kill(); _ = cmd.Wait() }()
	for {
		b := make([]byte, packetSize)
		if _, err := io.ReadFull(out, b); err != nil || !unmuted() {
			return
		}
		select {
		case frames <- b:
		case <-ctx.Done():
			return
		}
	}
}
func controls(ch chan<- control) { readControls(os.Stdin, ch) }
func readControls(in io.Reader, ch chan<- control) {
	defer close(ch)
	s := bufio.NewScanner(in)
	s.Buffer(make([]byte, 8192), 8192)
	for s.Scan() {
		var v control
		if json.Unmarshal(s.Bytes(), &v) != nil {
			return
		}
		ch <- v
	}
}

func duplex(id string) {
	if !canStart(id) {
		json.NewEncoder(os.Stdout).Encode(message{Kind: "expired"})
		return
	}
	session(id, 300*time.Second)
}
func session(id string, limit time.Duration) {
	signal.Ignore(syscall.SIGPIPE)
	mainCtx, release := signal.NotifyContext(context.Background(), syscall.SIGHUP, syscall.SIGTERM, syscall.SIGINT)
	defer release()
	ctx, kill := context.WithTimeout(mainCtx, limit)
	defer kill()
	incoming := make(chan control, 2)
	go controls(incoming)
	enc := json.NewEncoder(os.Stdout)
	emit := func(m message) bool { return enc.Encode(m) == nil }
	w := wake()
	exe, _ := os.Executable()
	status := admit(ctx, id, w)
	if status != "ready" {
		emit(message{Kind: status})
		return
	}
	if !emit(message{Kind: "ready", Wake: w, Input: true, Transfer: true, Prepare: true, PCM: true}) {
		return
	}
	first, ok := firstRequest(ctx, incoming)
	if !ok {
		return
	}
	if !playbackReady(ctx, id, w) {
		emit(message{Kind: "busy"})
		return
	}
	write := writePCM
	if first.Sums {
		write = writeSums
	}
	canTransfer := func() bool { return owns(id, w) && allowed() && playerSafe() && noDecoder() }
	if first.Op == "handoff" {
		transfer(ctx, 0, incoming, func() {}, canTransfer, emit)
		return
	}
	lit := indicator()
	var pending sync.WaitGroup
	var candidate *prepared
	var playing context.CancelFunc
	var current *utterance
	var frames chan []byte
	events := make(chan message, 8)
	sequence := 0
	stopped := false
	var audioPipe *voicePCM
	request := func(req control) {
		if playing != nil {
			playing()
		}
		var sub context.Context
		sub, playing = context.WithCancel(ctx)
		stopped = false
		sequence = req.N
		pending.Add(1)
		u := new(utterance)
		current = u
		cache := candidate
		candidate = nil
		audioPipe = nil
		if req.Op == "stream" {
			cache.drop()
			pipe := newPCM()
			audioPipe = pipe
			go func() { defer pending.Done(); streamPlayer(sub, req.N, pipe, events, u, id, w) }()
			return
		}
		go func() { defer pending.Done(); defer cache.drop(); play(sub, req, events, u, id, w, cache) }()
	}
	startMic := func() {
		frames = make(chan []byte, 5)
		pending.Add(1)
		go func() { defer pending.Done(); record(ctx, frames) }()
	}
	var drainOnce sync.Once
	drain := func() {
		drainOnce.Do(func() {
			kill()
			candidate.drop()
			pending.Wait()
			if lit && releaseLight(id, w, wake(), read()) {
				light("shut")
			}
		})
	}
	defer drain()
	// Bound a stalled network independently from writes to stdout.
	var pulse sync.Mutex
	last := time.Now()
	go func() {
		tick := time.NewTicker(250 * time.Millisecond)
		defer tick.Stop()
		for {
			select {
			case <-ctx.Done():
				return
			case <-tick.C:
				pulse.Lock()
				since := time.Since(last)
				pulse.Unlock()
				if since > 3*time.Second || !unmuted() {
					kill()
					return
				}
			}
		}
	}()
	if first.Op == "listen" || first.Op == "stream" {
		startMic()
	}
	if first.Op != "listen" {
		request(first)
	}
	tick := time.NewTicker(180 * time.Millisecond)
	defer tick.Stop()
	lastCheck := time.Now()
	for {
		select {
		case <-ctx.Done():
			return
		case req, ok := <-incoming:
			if !ok || req.Op == "close" {
				return
			}
			pulse.Lock()
			last = time.Now()
			pulse.Unlock()
			switch req.Op {
			case "ping":
			case "prepare":
				if req.N != sequence+1 || req.N > 24 || len([]rune(req.Text)) > 34 || req.Text == "" || !unmuted() {
					return
				}
				candidate.drop()
				candidate = prepareLocal(ctx, req, &pending)
			case "discard":
				if candidate != nil && req.N == candidate.n {
					candidate.drop()
					candidate = nil
				}
			case "handoff":
				if req.N != sequence || req.Text != "" {
					return
				}
				transfer(mainCtx, sequence, incoming, drain, canTransfer, emit)
				return
			case "hold", "release":
				if req.N == sequence && !stopped && current != nil && !current.hold(req.Op == "hold") {
					return
				}
			case "interrupt":
				if req.N == sequence && !stopped && playing != nil {
					stopped = true
					playing()
					if !emit(message{Kind: "cut", N: sequence}) {
						return
					}
				}
			case "pcm", "finish", "failed":
				if stopped || req.N != sequence {
					continue
				}
				if !audioPipe.accept(req) {
					emit(message{Kind: "tts_error", N: sequence})
					return
				}
			case "speak", "stream":
				if req.Op == "stream" && req.Text != "" {
					return
				}
				if req.N != sequence+1 || req.N > 24 || len([]rune(req.Text)) > 320 || !unmuted() {
					return
				}
				request(req)
			default:
				return
			}
		case <-tick.C:
			if _, err := os.Stat(exe); err != nil {
				return
			}
			if !unmuted() {
				return
			}
			if t := wake(); w != "" && t != "" && t != w {
				emit(message{Kind: "wake"})
				return
			}
			if latest := read(); id != "" && latest.ID != "" && (latest.ID != id || latest.Native) {
				emit(message{Kind: "wake"})
				return
			}
			if time.Since(lastCheck) > 550*time.Millisecond {
				if !allowed() || !playerSafe() {
					emit(message{Kind: "busy"})
					return
				}
				lastCheck = time.Now()
			}
		case m := <-events:
			if m.N != sequence || stopped {
				continue
			}
			if m.Kind == "playing" && frames == nil {
				startMic()
			}
			if !emit(m) {
				return
			}
			if m.Kind == "busy" || m.Kind == "play_error" || m.Kind == "tts_error" {
				return
			}
		case b, ok := <-frames:
			if !ok || !unmuted() {
				return
			}
			if !write(os.Stdout, b) {
				return
			}
		}
	}
}

// The firmware replaces its entire event file after accepting an Nlp.Request.
// Empty wake metadata can still belong to this session. A later user wake
// or operating directive is never ours to clear.
func releaseLight(id, origin, now string, t turn) bool {
	if id == "" || origin == "" || t.Native {
		return false
	}
	if now != "" && now != origin {
		return false
	}
	return t.ID == "" || t.ID == id
}

func folderName() string {
	exe, err := os.Executable()
	if err != nil {
		return ""
	}
	return filepath.Base(filepath.Dir(exe))
}
