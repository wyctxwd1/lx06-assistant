package main

import (
	"context"
	"encoding/binary"
	"encoding/json"
	"errors"
	"io"
	"net"
	"net/http"
	"sync/atomic"
	"testing"
	"time"
)

func stubChannel(t *testing.T, c *Cloud, op byte, payload []byte) net.Conn {
	t.Helper()
	caller, server := net.Pipe()
	t.Cleanup(func() { caller.Close() })
	_ = caller.SetDeadline(time.Now().Add(3 * time.Second))
	go c.transaction(context.Background(), op, server)
	var tag [1]byte
	if _, err := io.ReadFull(caller, tag[:]); err != nil || tag[0] != op {
		t.Fatal("not ready", err)
	}
	if binary.Write(caller, binary.BigEndian, uint32(len(payload))) != nil {
		t.Fatal("header")
	}
	if _, err := caller.Write(payload); err != nil {
		t.Fatal(err)
	}
	return caller
}
func TestCancelOnlyOldSpeechAndNeverReissue(t *testing.T) {
	c := fake(t, nil)
	inFlight := make(chan struct{}, 2)
	canceled := make(chan struct{}, 2)
	var sent atomic.Int32
	c.transport = mock(func(r *http.Request) (*http.Response, error) {
		defer r.Body.Close()
		sent.Add(1)
		switch r.URL.Path {
		case "/v1/tools/tts":
			inFlight <- struct{}{}
			<-r.Context().Done()
			canceled <- struct{}{}
			return nil, r.Context().Err()
		case "/v1/tools/asr":
			return mockHTTP("application/json", []byte(`{"duration_ms":1000,"text":"改成上海"}`)), nil
		case "/chat/completions":
			return mockHTTP("application/json", []byte(`{"choices":[{"message":{"content":"上海有外滩。"},"finish_reason":"stop"}]}`)), nil
		}
		return nil, errors.New("unexpected request")
	})
	stale := stubChannel(t, c, 'T', []byte(`{"text":"介绍苏州。","voice":"stella"}`))
	select {
	case <-inFlight:
	case <-time.After(time.Second):
		t.Fatal("no TTS")
	}
	// A different channel must complete while the synthesizer has not sent a single byte.
	next := stubChannel(t, c, 'A', make([]byte, 32000))
	var text Obj
	if json.NewDecoder(next).Decode(&text) != nil || text["text"] != "改成上海" {
		t.Fatal(text)
	}
	_ = stale.Close()
	select {
	case <-canceled:
	case <-time.After(time.Second):
		t.Fatal("stale HTTP call not canceled")
	}
	answer := stubChannel(t, c, 'M', []byte(`{"messages":[{"role":"user","content":"改成上海"}]}`))
	var out Result
	if json.NewDecoder(answer).Decode(&out) != nil || out.Answer != "上海有外滩。" || sent.Load() != 3 {
		t.Fatal(out, sent.Load())
	}
}
func TestSessionRejectsCrossedAndUnboundedInput(t *testing.T) {
	c := fake(t, nil)
	var network atomic.Int32
	c.transport = mock(func(r *http.Request) (*http.Response, error) { network.Add(1); return nil, errors.New("unexpected") })
	for kind, body := range map[byte][]byte{'A': make([]byte, 3201), 'M': []byte(`{"pcm":"bad"}`), 'T': []byte(`{"pcm":"AAAA"}`)} {
		s := stubChannel(t, c, kind, body)
		var result Obj
		if json.NewDecoder(s).Decode(&result) == nil && result["error"] == nil {
			t.Fatal("payload escaped", kind)
		}
	}
	for _, kind := range []byte{'A', 'T', 'M'} {
		caller, server := net.Pipe()
		_ = caller.SetDeadline(time.Now().Add(time.Second))
		go c.transaction(context.Background(), kind, server)
		var b [1]byte
		if _, e := io.ReadFull(caller, b[:]); e != nil || b[0] != kind {
			t.Fatal(e)
		}
		if e := binary.Write(caller, binary.BigEndian, uint32(0xffffffff)); e != nil {
			t.Fatal(e)
		}
		if _, e := caller.Read(b[:]); !errors.Is(e, io.EOF) {
			t.Fatal("accepted oversized frame")
		}
		caller.Close()
	}
	if network.Load() != 0 {
		t.Fatal("unexpected remote request")
	}
}
