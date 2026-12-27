package main

import (
	"fmt"
	"os"
	"path/filepath"
	"runtime"
	"strings"
	"syscall"
	"time"
)

// No command, file path, hostname, URL or credential supplied by the model.
// On OpenWrt use only local kernel accounting. The Mac can use a fresh
// numeric snapshot from an independent operator, never a router login.
type health struct {
	total, available, overlay, usb int64
	load                           float64
	def, clash, list               bool
	at                             int64
}

func (h health) valid(now int64) bool {
	return h.at <= now && now-h.at <= 120 && h.total > 0 && h.total < 2<<20 && h.available > 0 && h.available <= h.total && h.load >= 0 && h.load < 1000 && h.overlay >= 0 && h.overlay < 1<<30 && h.usb >= -1 && h.usb < 1<<40
}
func (h health) summary() string {
	return h.report("health")
}
func (h health) report(scope string) string {
	usb := "未挂载"
	if h.usb >= 0 {
		usb = fmt.Sprintf("剩余%.1f吉字节", float64(h.usb)/(1<<20))
	}
	seen := func(b bool) string {
		if b {
			return "可见"
		}
		return "未检测到"
	}
	out := time.Unix(h.at, 0).Format("15点04分05秒") + "主路由采样。"
	if scope == "health" || scope == "router_memory" {
		out += fmt.Sprintf("系统内存共%d兆，可用%d兆，约百分之%d。一分钟负载%.2f。", h.total/1024, h.available/1024, (h.available*100+h.total/2)/h.total, h.load)
		if h.available*3 >= h.total {
			out += "这次采样内存余量充足。"
		}
	}
	if scope == "health" || scope == "router_disk" {
		out += fmt.Sprintf("内部可写空间剩余%d兆，U盘%s。", h.overlay/1024, usb)
	}
	if scope == "health" || scope == "router_services" {
		out += fmt.Sprintf("拨号默认路由%s，OpenClash进程%s，OpenList进程%s。", seen(h.def), seen(h.clash), seen(h.list))
	}
	return out
}
func snapshotHealth(raw string, now int64) (health, bool) {
	var h health
	var d, c, l int
	n, e := fmt.Sscan(raw, &h.at, &h.total, &h.available, &h.load, &h.overlay, &h.usb, &d, &c, &l)
	if e != nil || n != 9 || len(strings.Fields(raw)) != 9 || d < 0 || d > 1 || c < 0 || c > 1 || l < 0 || l > 1 || !h.valid(now) {
		return health{}, false
	}
	h.def = d == 1
	h.clash = c == 1
	h.list = l == 1
	return h, true
}
func readHealth(dir string) (health, bool) {
	now := time.Now().Unix()
	if runtime.GOOS == "darwin" {
		file := filepath.Join(dir, "mx8500.sample")
		info, err := os.Lstat(file)
		if err != nil || !info.Mode().IsRegular() || info.Mode().Perm()&0077 != 0 || info.Size() > 150 {
			return health{}, false
		}
		raw, err := os.ReadFile(file)
		if err != nil {
			return health{}, false
		}
		return snapshotHealth(string(raw), now)
	}
	var h health
	read := func(name string) string { b, _ := os.ReadFile(name); return strings.TrimSpace(string(b)) }
	if runtime.GOOS != "linux" || read("/tmp/sysinfo/board_name") != "linksys,mx8500" {
		return h, false
	}
	h.at = now
	h.usb = -1
	h.overlay = -1
	for _, line := range strings.Split(read("/proc/meminfo"), "\n") {
		if strings.HasPrefix(line, "MemTotal:") {
			fmt.Sscanf(line, "MemTotal: %d", &h.total)
		}
		if strings.HasPrefix(line, "MemAvailable:") {
			fmt.Sscanf(line, "MemAvailable: %d", &h.available)
		}
	}
	if _, err := fmt.Sscan(read("/proc/loadavg"), &h.load); err != nil {
		return h, false
	}
	for _, line := range strings.Split(read("/proc/net/route"), "\n") {
		f := strings.Fields(line)
		if len(f) >= 2 && f[0] == "pppoe-wan" && f[1] == "00000000" {
			h.def = true
		}
	}
	for _, s := range strings.Split(read("/proc/mounts"), "\n") {
		f := strings.Fields(s)
		if len(f) < 2 || (f[1] != "/overlay" && f[1] != "/mnt/usb-services") {
			continue
		}
		var st syscall.Statfs_t
		if syscall.Statfs(f[1], &st) != nil {
			return h, false
		}
		free := int64(st.Bavail) * int64(st.Bsize) / 1024
		if f[1] == "/overlay" {
			h.overlay = free
		} else {
			h.usb = free
		}
	}
	files, _ := filepath.Glob("/proc/[0-9]*/comm")
	for _, file := range files {
		switch read(file) {
		case "clash", "mihomo":
			h.clash = true
		case "openlist":
			h.list = true
		}
	}
	return h, h.valid(now)
}
