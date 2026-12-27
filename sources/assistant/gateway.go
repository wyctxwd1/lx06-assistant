package main

// A single worker per wake. The controller passes a private socket for each
// in-flight operation, never a name, port or external address. Closing that
// socket cancels just its HTTP request. A late packet cannot enter another turn.
import (
	"context"
	"encoding/binary"
	"encoding/json"
	"errors"
	"io"
	"net"
	"os"
	"sync"
	"syscall"
	"time"
)

func gatewayChannel(f *os.File) (byte, *net.UnixConn, error) {
	var tag [1]byte
	rights := make([]byte, syscall.CmsgSpace(4))
	n, size, flags, _, err := syscall.Recvmsg(int(f.Fd()), tag[:], rights, 0)
	if err != nil {
		return 0, nil, err
	}
	if n == 0 {
		return 0, nil, io.EOF
	}
	parts, err := syscall.ParseSocketControlMessage(rights[:size])
	if err != nil || len(parts) == 0 {
		return 0, nil, errSpeech
	}
	var fds []int
	for i := range parts {
		files, e := syscall.ParseUnixRights(&parts[i])
		if e != nil {
			err = e
			continue
		}
		fds = append(fds, files...)
	}
	if err != nil || flags&syscall.MSG_CTRUNC != 0 || len(fds) != 1 || len(parts) != 1 {
		for _, fd := range fds {
			_ = syscall.Close(fd)
		}
		return 0, nil, errSpeech
	}
	socket := os.NewFile(uintptr(fds[0]), "private")
	conn, err := net.FileConn(socket)
	_ = socket.Close()
	if err != nil {
		return 0, nil, err
	}
	unix, ok := conn.(*net.UnixConn)
	if !ok {
		conn.Close()
		return 0, nil, errSpeech
	}
	return tag[0], unix, nil
}

func (c *Cloud) transaction(root context.Context, kind byte, conn net.Conn) {
	defer conn.Close()
	max, wait := uint32(0), 22*time.Second
	switch kind {
	case 'M':
		max = 256 << 10
	case 'A':
		max = 960000
		wait = 9 * time.Second
	case 'T':
		max = 4096
	default:
		return
	}
	until := time.Now().Add(wait)
	_ = conn.SetDeadline(until)
	ctx, cancel := context.WithDeadline(root, until)
	defer cancel()
	detach := context.AfterFunc(ctx, func() { _ = conn.Close() })
	defer detach()
	// Keep the sender's descriptor alive until net.FileConn owns it, even on
	// systems that can retire an in-flight UNIX socket before the first read.
	if _, err := conn.Write([]byte{kind}); err != nil {
		return
	}
	var n uint32
	if binary.Read(conn, binary.BigEndian, &n) != nil || n == 0 || n > max {
		return
	}
	body := make([]byte, n)
	if _, err := io.ReadFull(conn, body); err != nil {
		return
	}

	// Exactly one request. EOF or any trailing input means the owner has
	// gone away or violated the framing. No retry in either case.
	go func() {
		var b [1]byte
		_, _ = conn.Read(b[:])
		cancel()
	}()
	out := json.NewEncoder(conn)
	if kind == 'M' {
		_ = c.answerStep(ctx, body, out)
		return
	}
	var result Obj
	var err error
	if kind == 'A' {
		result, err = c.decodeSpeech(ctx, body)
	} else {
		var utterance struct {
			Text  string
			Voice string
		}
		if json.Unmarshal(body, &utterance) != nil {
			return
		}
		result, err = c.synthesize(ctx, utterance.Voice, utterance.Text, func(p []byte) error { return out.Encode(Obj{"audio": p}) })
	}
	if err != nil {
		result = Obj{"error": "语音服务未完成"}
	}
	_ = out.Encode(result)
}

func (c *Cloud) gateway(control *os.File) error {
	ctx, cancel := context.WithCancel(context.Background())
	var group sync.WaitGroup
	defer group.Wait()
	defer cancel()
	slots := make(chan struct{}, 5)
	for {
		kind, conn, err := gatewayChannel(control)
		if errors.Is(err, syscall.EINTR) {
			continue
		}
		if errors.Is(err, io.EOF) {
			return nil
		}
		if err != nil {
			return err
		}
		select {
		case slots <- struct{}{}:
			group.Add(1)
			go func(k byte, s *net.UnixConn) {
				defer group.Done()
				defer func() { <-slots }()
				c.transaction(ctx, k, s)
			}(kind, conn)
		default:
			_ = conn.Close()
		}
	}
}
