package main

// Opt-in speech. No device ID, transcript history, file, proxy address or URL
// is accepted on this interface. Each input is one completed utterance.
import (
	"bufio"
	"bytes"
	"context"
	"encoding/binary"
	"encoding/json"
	"errors"
	"io"
	"mime"
	"mime/multipart"
	"net/http"
	"os"
	"strings"
	"time"
	"unicode/utf8"
)

type speechRequest struct {
	PCM   []byte `json:"pcm,omitempty"`
	Text  string `json:"text,omitempty"`
	Voice string `json:"voice,omitempty"`
}

var errSpeech = errors.New("语音服务没有返回完整结果")

func (c *Cloud) voiceHTTP(ctx context.Context, kind, mimeType string, data []byte) (*http.Response, error) {
	if kind != "asr" && kind != "tts" {
		return nil, errSpeech
	}
	key, e := c.apiKey()
	if e != nil {
		return nil, e
	}
	req, e := http.NewRequestWithContext(ctx, "POST", "https://api.deepseek.com/v1/tools/"+kind, bytes.NewReader(data))
	if e != nil {
		return nil, errSpeech
	}
	req.Header.Set("Authorization", "Bearer "+key)
	req.Header.Set("Content-Type", mimeType)
	client := http.Client{Transport: c.transport, CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }}
	res, e := client.Do(req)
	if e != nil {
		return nil, errSpeech
	}
	if res.StatusCode != 200 {
		res.Body.Close()
		return nil, errSpeech
	}
	return res, nil
}

func (c *Cloud) decodeSpeech(ctx context.Context, pcm []byte) (Obj, error) {
	if len(pcm) < 3200 || len(pcm) > 960000 || len(pcm)%2 != 0 {
		return nil, errSpeech
	}
	var data bytes.Buffer
	body := multipart.NewWriter(&data)
	field, e := body.CreateFormFile("file", "phrase.wav")
	if e != nil {
		return nil, errSpeech
	}
	var wav [44]byte
	copy(wav[:], "RIFF")
	copy(wav[8:], "WAVEfmt ")
	copy(wav[36:], "data")
	le := binary.LittleEndian
	le.PutUint32(wav[4:], uint32(len(pcm)+36))
	le.PutUint32(wav[16:], 16)
	le.PutUint16(wav[20:], 1)
	le.PutUint16(wav[22:], 1)
	le.PutUint32(wav[24:], 16000)
	le.PutUint32(wav[28:], 32000)
	le.PutUint16(wav[32:], 2)
	le.PutUint16(wav[34:], 16)
	le.PutUint32(wav[40:], uint32(len(pcm)))
	if _, e = field.Write(wav[:]); e != nil {
		return nil, errSpeech
	}
	if _, e = field.Write(pcm); e != nil || body.Close() != nil {
		return nil, errSpeech
	}
	response, e := c.voiceHTTP(ctx, "asr", body.FormDataContentType(), data.Bytes())
	if e != nil {
		return nil, e
	}
	defer response.Body.Close()
	var v struct {
		Text     *string `json:"text"`
		Duration int     `json:"duration_ms"`
	}
	b, e := io.ReadAll(io.LimitReader(response.Body, 16385))
	if e != nil || len(b) > 16384 || json.Unmarshal(b, &v) != nil || v.Text == nil || utf8.RuneCountInString(*v.Text) > 500 {
		return nil, errSpeech
	}
	diff := v.Duration - len(pcm)/32
	if v.Duration <= 0 || diff < -120 || diff > 120 {
		return nil, errSpeech
	}
	return Obj{"text": strings.TrimSpace(*v.Text), "duration": v.Duration}, nil
}

func (c *Cloud) synthesize(ctx context.Context, voice, text string, send func([]byte) error) (Obj, error) {
	if (voice != "stella" && voice != "tide") || strings.TrimSpace(text) == "" || utf8.RuneCountInString(text) > 320 || sensitive.MatchString(text) {
		return nil, errSpeech
	}
	data, _ := json.Marshal(Obj{"voice_id": voice, "format": "pcm", "text": text, "filter_markdown": true})
	res, err := c.voiceHTTP(ctx, "tts", "application/json", data)
	if err != nil {
		return nil, err
	}
	defer res.Body.Close()
	kind, attrs, err := mime.ParseMediaType(res.Header.Get("Content-Type"))
	if err != nil || kind != "audio/pcm" {
		return nil, errSpeech
	}
	for k, v := range map[string]string{"rate": "24000", "bits": "16", "channels": "1", "encoding": "signed-integer"} {
		if a, ok := attrs[k]; ok && a != v {
			return nil, errSpeech
		}
	}
	const max = 48000 * 90
	if res.ContentLength > max {
		return nil, errSpeech
	}
	total := 0
	packet := make([]byte, 3840) // 80 ms per chunk, no whole response buffered here.
	for {
		n, e := io.ReadFull(res.Body, packet)
		if e != nil && e != io.EOF && e != io.ErrUnexpectedEOF {
			return nil, errSpeech
		}
		if n%2 != 0 || total+n > max || ctx.Err() != nil {
			return nil, errSpeech
		}
		total += n
		if n > 0 {
			if total == n && (n < 3200 || bytes.HasPrefix(packet[:n], []byte("RIFF"))) {
				return nil, errSpeech
			}
			if send(packet[:n]) != nil {
				return nil, errSpeech
			}
		}
		if e != nil {
			break
		}
	}
	if total < 3200 || res.ContentLength >= 0 && int64(total) != res.ContentLength {
		return nil, errSpeech
	}
	return Obj{"bytes": total}, nil
}

func (c *Cloud) speech(ctx context.Context, b []byte, flush func([]byte) error) (Obj, error) {
	var req speechRequest
	dec := json.NewDecoder(bytes.NewReader(b))
	dec.DisallowUnknownFields()
	if dec.Decode(&req) != nil || dec.Decode(new(any)) != io.EOF {
		return nil, errSpeech
	}
	if req.PCM != nil {
		if req.Text != "" || req.Voice != "" {
			return nil, errSpeech
		}
		return c.decodeSpeech(ctx, req.PCM)
	}
	return c.synthesize(ctx, req.Voice, req.Text, flush)
}

func runSpeech() {
	dir := os.Getenv("LX06_KEYS")
	if dir == "" {
		return
	}
	serveSpeech(os.Stdin, os.Stdout, &Cloud{dir: dir})
}
func serveSpeech(reader io.Reader, writer io.Writer, c *Cloud) {
	in := bufio.NewScanner(reader)
	in.Buffer(make([]byte, 8192), 1300000)
	out := json.NewEncoder(writer)
	for in.Scan() {
		ctx, cancel := context.WithTimeout(context.Background(), 20*time.Second)
		result, err := c.speech(ctx, in.Bytes(), func(data []byte) error { return out.Encode(Obj{"audio": data}) })
		cancel()
		if err != nil {
			result = Obj{"error": "语音服务未完成"}
		}
		if out.Encode(result) != nil {
			return
		}
	}
}
