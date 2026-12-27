package main

import (
	"bytes"
	"context"
	"encoding/binary"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"os"
	"strings"
	"testing"
	"time"
)

func mockHTTP(s string, data []byte) *http.Response {
	return &http.Response{StatusCode: 200, Header: http.Header{"Content-Type": []string{s}}, Body: io.NopCloser(bytes.NewReader(data)), ContentLength: int64(len(data))}
}
func TestASRInput(t *testing.T) {
	c := fake(t, nil)
	calls := 0
	clip := bytes.Repeat([]byte{3, 1}, 16000)
	c.transport = mock(func(r *http.Request) (*http.Response, error) {
		calls++
		if r.URL.String() != "https://api.deepseek.com/v1/tools/asr" || r.Method != "POST" {
			t.Fatal("endpoint")
		}
		mr, e := r.MultipartReader()
		if e != nil {
			t.Fatal(e)
		}
		f, e := mr.NextPart()
		if e != nil || f.FormName() != "file" || f.FileName() != "phrase.wav" {
			t.Fatal(e)
		}
		wav, _ := io.ReadAll(f)
		if len(wav) != len(clip)+44 || string(wav[:4]) != "RIFF" || !bytes.Equal(wav[44:], clip) || binary.LittleEndian.Uint32(wav[24:]) != 16000 || binary.LittleEndian.Uint16(wav[22:]) != 1 {
			t.Fatal("wav")
		}
		if _, e = mr.NextPart(); e != io.EOF {
			t.Fatal("unexpected form data")
		}
		return mockHTTP("application/json", []byte(`{"duration_ms":1000,"text":"换成上海。"}`)), nil
	})
	ctx := context.Background()
	for _, n := range []int{0, 3199, 3201, 960002} {
		if _, e := c.decodeSpeech(ctx, make([]byte, n)); e == nil {
			t.Fatal("length")
		}
	}
	v, e := c.decodeSpeech(ctx, clip)
	if e != nil || v["text"] != "换成上海。" || calls != 1 {
		t.Fatal(v, e, calls)
	}
}
func TestSpeechBytes(t *testing.T) {
	for _, test := range []struct {
		mime       string
		size       int
		broken, ok bool
	}{
		{"audio/pcm; rate=24000; bits=16; channels=1", 6500, false, true},
		{"audio/pcm; rate=16000", 6600, false, false}, {"audio/wav", 6600, false, false},
		{"audio/pcm", 7681, false, false}, {"audio/pcm", 7680, true, false}, {"application/json", 10000, false, false},
		{"audio/pcm", 1, false, false}, {"audio/pcm", 48000 * 91, false, false},
	} {
		c := fake(t, nil)
		c.transport = mock(func(r *http.Request) (*http.Response, error) {
			if r.URL.String() != "https://api.deepseek.com/v1/tools/tts" || r.Method != "POST" {
				t.Fatal("endpoint")
			}
			var info Obj
			if json.NewDecoder(r.Body).Decode(&info) != nil || info["voice_id"] != "stella" || info["format"] != "pcm" || len(info) != 4 {
				t.Fatal("bad synthesis request")
			}
			raw := mockHTTP(test.mime, make([]byte, test.size))
			if test.broken {
				raw.ContentLength++
			}
			return raw, nil
		})
		n := 0
		v, e := c.synthesize(context.Background(), "stella", "你好。", func(packet []byte) error {
			if len(packet) > 3840 || len(packet)%2 != 0 {
				t.Fatal("frame")
			}
			n += len(packet)
			return nil
		})
		if test.ok != (e == nil) || test.ok && (n != test.size || v["bytes"] != n) {
			t.Fatal(test, e)
		}
	}
}
func TestRejectSpeechPermissions(t *testing.T) {
	c := fake(t, nil)
	for _, row := range []string{`{"text":"你好","voice":"other"}`, `{"text":"a","pcm":"AQID","voice":"tide"}`, `{"voice":"stella","url":"https://example.invalid","text":"c"}`, `{"text":"密码是","voice":"tide"}`, `{"voice":"tide"}{}`} {
		if _, e := c.speech(context.Background(), []byte(row), nil); e == nil {
			t.Fatal(row)
		}
	}
}
func TestMetadataWithoutLocation(t *testing.T) {
	messages := []Obj{{"role": "system", "content": "s"}, {"role": "user", "content": "明天"}, {"role": "assistant", "content": ""}, {"role": "tool", "content": "ok"}}
	out := withCalendar(messages, time.Date(2026, 12, 27, 11, 0, 0, 0, time.UTC))
	if len(out) != 5 || out[1]["role"] != "latest_reminder" || out[1]["content"] != "2026-12-27,星期日,,App,中文" || out[2]["role"] != "user" || messages[1]["role"] != "user" {
		t.Fatal(out)
	}
}

// This helper is compiled only into a test binary. It can run in a networkless
// appliance container to profile all framed workers with a stub transport.
func TestIsolatedHost(t *testing.T) {
	mode := os.Getenv("LX06_STUB")
	if mode == "" {
		t.Skip("isolated load test")
	}
	c := fake(t, nil)
	c.transport = mock(func(r *http.Request) (*http.Response, error) {
		switch r.URL.Path {
		case "/v1/tools/asr":
			mr, e := r.MultipartReader()
			if e != nil {
				t.Fatal(e)
			}
			f, e := mr.NextPart()
			if e != nil {
				t.Fatal(e)
			}
			n, e := io.Copy(io.Discard, f)
			if e != nil {
				t.Fatal(e)
			}
			return mockHTTP("application/json", []byte(fmt.Sprintf(`{"duration_ms":%d,"text":"换成上海。"}`, (n-44)/32))), nil
		case "/v1/tools/tts":
			return mockHTTP("audio/pcm", make([]byte, 48000*3)), nil
		case "/chat/completions":
			return mockHTTP("application/json", []byte(`{"choices":[{"message":{"content":"这次介绍上海。"},"finish_reason":"stop"}]}`)), nil
		}
		return nil, fmt.Errorf("forbidden")
	})
	if mode == "session" {
		if c.gateway(os.Stdin) != nil {
			t.Fatal("session protocol")
		}
	} else if mode == "model" {
		if serveWorker(os.Stdin, os.Stdout, c) != nil {
			t.Fatal("model protocol")
		}
	} else if strings.HasPrefix(mode, "synthetic-") {
		serveSpeech(os.Stdin, os.Stdout, c)
	} else {
		t.Fatal("mode")
	}
}
