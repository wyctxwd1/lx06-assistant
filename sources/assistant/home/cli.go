package home

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strings"
	"syscall"
	"time"
)

// mijia-go runs unmodified, with a private profile used only for this app.
// Its session is managed by the CLI. No cookie or token traverses the model.
type localCLI struct {
	file, dir string
	qr        io.Writer
}

var errProfile = errors.New("请在这台设备上重新检查米家接入和网络")

func Local() (*localCLI, error) {
	exe, e := os.Executable()
	if e != nil {
		return nil, e
	}
	root, e := os.UserHomeDir()
	if e != nil || !filepath.IsAbs(root) {
		return nil, errProfile
	}
	file := "mijia"
	if runtime.GOOS == "linux" {
		file += "-linux-arm64"
	}
	return &localCLI{filepath.Join(filepath.Dir(exe), "providers", file), filepath.Join(root, ".config", "lx06-home", "mi-home"), nil}, nil
}
func owner(i os.FileInfo) bool {
	st, ok := i.Sys().(*syscall.Stat_t)
	return ok && int(st.Uid) == os.Geteuid()
}
func (a *localCLI) secure() error {
	full, e := filepath.EvalSymlinks(a.dir)
	if e != nil || full != a.dir {
		return errProfile
	}
	i, e := os.Lstat(full)
	if e != nil || !i.IsDir() || !owner(i) || i.Mode().Perm()&0077 != 0 {
		return errProfile
	}
	return nil
}
func (a *localCLI) load() (Catalog, error) {
	if _, e := os.Lstat(a.dir); os.IsNotExist(e) {
		return Catalog{}, nil
	}
	if a.secure() != nil {
		return nil, errProfile
	}
	p := filepath.Join(a.dir, "bindings.json")
	st, e := os.Lstat(p)
	if os.IsNotExist(e) {
		return Catalog{}, nil
	}
	if e != nil || !st.Mode().IsRegular() || !owner(st) || st.Mode().Perm()&0077 != 0 || st.Size() > 32768 {
		return nil, errProfile
	}
	f, e := os.Open(p)
	if e != nil {
		return nil, errProfile
	}
	defer f.Close()
	var c Catalog
	dec := json.NewDecoder(io.LimitReader(f, 32769))
	dec.DisallowUnknownFields()
	if dec.Decode(&c) != nil || c == nil || dec.Decode(new(any)) != io.EOF || c.check() != nil {
		return nil, errProfile
	}
	return c, nil
}
func (a *localCLI) save(c Catalog) error {
	if a.secure() != nil || c == nil || c.check() != nil {
		return errProfile
	}
	fd, e := os.CreateTemp(a.dir, ".bindings-*")
	if e != nil {
		return e
	}
	defer os.Remove(fd.Name())
	err := json.NewEncoder(fd).Encode(c)
	if e = fd.Sync(); err == nil {
		err = e
	}
	if e = fd.Close(); err == nil {
		err = e
	}
	if err != nil {
		return err
	}
	return os.Rename(fd.Name(), filepath.Join(a.dir, "bindings.json"))
}

type limited struct{ bytes.Buffer }

func (l *limited) Write(buf []byte) (int, error) {
	if l.Len()+len(buf) > 1<<20 {
		return 0, errProfile
	}
	return l.Buffer.Write(buf)
}

func (a *localCLI) Call(ctx context.Context, out any, args ...string) error {
	if a.secure() != nil || len(args) < 2 {
		return errProfile
	}
	i, e := os.Lstat(a.file)
	if e != nil || !i.Mode().IsRegular() || i.Mode()&0022 != 0 || !owner(i) {
		return errProfile
	}
	var buf limited
	argv := append([]string{"--config-dir", a.dir, "--timeout", "8s"}, args...)
	command := exec.CommandContext(ctx, a.file, argv...)
	command.Dir = a.dir
	command.Env = []string{"HOME=" + a.dir, "LANG=zh_CN.UTF-8", "PATH=/usr/bin:/bin:/usr/sbin:/sbin"}
	command.WaitDelay = time.Second
	command.Stdout = &buf
	if args[0] == "auth" && args[1] == "login" {
		if a.qr == nil {
			return errProfile
		}
		command.Stderr = a.qr
	}
	if command.Run() != nil || ctx.Err() != nil {
		return errProfile
	}
	var x struct {
		Schema string          `json:"schema_version"`
		OK     bool            `json:"ok"`
		Data   json.RawMessage `json:"data"`
	}
	if json.Unmarshal(buf.Bytes(), &x) != nil || !x.OK || x.Schema != "1" {
		return errProfile
	}
	if out != nil && (len(x.Data) == 0 || strings.TrimSpace(string(x.Data)) == "null" || json.Unmarshal(x.Data, out) != nil) {
		return errProfile
	}
	return nil
}
