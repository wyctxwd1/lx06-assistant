package home

import (
	"bufio"
	"context"
	"fmt"
	"io"
	"os"
	"strconv"
	"strings"
	"time"
	"unicode"
)

// Setup is an explicit local terminal operation. It is not registered as a
// conversational tool. Device names are untrusted and are only rendered here.
func safeLabel(s string) string {
	var out []rune
	for _, r := range s {
		if unicode.IsPrint(r) && !unicode.Is(unicode.Cf, r) {
			out = append(out, r)
		}
		if len(out) >= 45 {
			break
		}
	}
	return string(out)
}

type wizard struct {
	in  *bufio.Scanner
	out io.Writer
	cli *localCLI
}

func (w wizard) line(prompt string) string {
	fmt.Fprint(w.out, prompt)
	if w.in.Scan() {
		return strings.TrimSpace(w.in.Text())
	}
	return ""
}
func (w wizard) resetAccess(ctx context.Context) error {
	a := w.cli
	if e := a.Call(ctx, nil, "policy", "read-only"); e != nil {
		return e
	}
	var policy struct {
		Devices []string `json:"allowed_devices"`
		Scenes  []string `json:"allowed_scenes"`
	}
	if e := a.Call(ctx, &policy, "policy", "show"); e != nil {
		return e
	}
	for kind, list := range map[string][]string{"device": policy.Devices, "scene": policy.Scenes} {
		for _, id := range list {
			if !idOK.MatchString(id) || a.Call(ctx, nil, "policy", "remove-"+kind, "--id", id) != nil {
				return errProfile
			}
		}
	}
	return nil
}
func (w wizard) run(ctx context.Context) error {
	a := w.cli
	if e := os.MkdirAll(a.dir, 0700); e != nil {
		return errProfile
	}
	cat, e := a.load()
	if e != nil {
		return e
	}
	fmt.Fprintln(w.out, "米家直连  ·  仅本机管理")
	fmt.Fprintln(w.out, (Household{Catalog: cat}).inventory().Message)
	fmt.Fprintln(w.out, "使用第三方开源 mijia-go 连接米家云。扫码建立的是账号会话，权限可能大于选中的设备。")
	fmt.Fprintln(w.out, "会话由命令行程序保存在当前用户的私有目录。仅选择的属性可供助手使用。不要把二维码或会话文件发给任何人。")
	op := w.line("[1] 连接或重选  [2] 仅检查  [3] 停用直连并退出本机登录  [回车] 退出  › ")
	if op == "" {
		return nil
	}
	if op == "3" {
		if w.line("解除本机的绑定和登录？输入 YES 确认  › ") != "YES" {
			return nil
		}
		if e = w.resetAccess(ctx); e != nil {
			return e
		}
		if e = a.save(Catalog{}); e != nil {
			return e
		}
		if e = a.Call(ctx, nil, "auth", "logout"); e != nil {
			return e
		}
		fmt.Fprintln(w.out, "已清除本机专用登录和绑定。可在小米账号中管理远端会话。")
		return nil
	}
	if op != "1" && op != "2" {
		return nil
	}
	var state struct {
		Signed bool `json:"signed_in"`
	}
	if a.Call(ctx, &state, "auth", "status") != nil {
		return errProfile
	}
	if op == "2" {
		if !state.Signed {
			fmt.Fprintln(w.out, "未登录。")
			return nil
		}
		if len(cat) == 0 {
			fmt.Fprintln(w.out, "有本机登录记录，尚未绑定。")
			return nil
		}
		return w.check(ctx, cat)
	}
	if !state.Signed {
		if e = w.resetAccess(ctx); e != nil {
			return e
		}
		if e = a.save(Catalog{}); e != nil {
			return e
		}
		fmt.Fprintln(w.out, "请用手机米家 App 扫码，核对账号和授权页面。无需输入密码。")
		a.qr = w.out
		if e = a.Call(ctx, &state, "auth", "login", "--wait", "150s"); e != nil || !state.Signed {
			return errProfile
		}
	}
	var devices []device
	if e = a.Call(ctx, &devices, "devices", "list"); e != nil {
		return e
	}
	selected := Catalog{}
	seen := map[string]bool{}
	for _, r := range appliances {
		var opts []device
		for _, d := range devices {
			if seen[d.DID] || !idOK.MatchString(d.DID) || !idOK.MatchString(d.Model) {
				continue
			}
			for _, class := range r.classes {
				if short(d.Spec, "device") == class {
					opts = append(opts, d)
					break
				}
			}
		}
		if len(opts) == 0 {
			continue
		}
		fmt.Fprintln(w.out, "\n选择"+r.label+"，回车跳过。名字相同且无法区分时请先在米家改名。")
		for i, d := range opts {
			fmt.Fprintf(w.out, "  %d  %s  %s\n", i+1, safeLabel(d.Name), safeLabel(d.Model))
		}
		input := w.line("编号  › ")
		if input == "" {
			continue
		}
		n, err := strconv.Atoi(input)
		if err != nil || n <= 0 || n > len(opts) {
			return errSchema
		}
		d := opts[n-1]
		var details discovery
		if e = a.Call(ctx, &details, "device", "inspect", "--id", d.DID); e != nil {
			return e
		}
		b, err := discover(r, d, details)
		if err != nil {
			fmt.Fprintln(w.out, "没有找到可核对的标准属性，已跳过。")
			continue
		}
		if b.Write {
			b.Write = strings.EqualFold(w.line("允许清楚的语音指令直接开关"+r.label+"？输入 Y 开启，回车只读  › "), "y")
		}
		selected[r.key] = b
		seen[b.DID] = true
	}
	if len(selected) == 0 {
		fmt.Fprintln(w.out, "未选中兼容设备。仅红外遥控的设备可能没有可读的电源属性。")
		return nil
	}
	fmt.Fprintln(w.out, (Household{Catalog: selected}).inventory().Message)
	if !strings.EqualFold(w.line("保存这次选择，替换直连清单？输入 Y 保存  › "), "y") {
		return nil
	}
	if e = w.resetAccess(ctx); e != nil {
		return e
	}
	hasWrites := false
	for _, b := range selected {
		if !b.Write {
			continue
		}
		hasWrites = true
		if a.Call(ctx, nil, "policy", "allow-device", "--id", b.DID) != nil {
			return errProfile
		}
	}
	if e = a.save(selected); e != nil {
		return e
	}
	if hasWrites {
		if e = a.Call(ctx, nil, "policy", "read-only", "--enabled=false"); e != nil {
			return e
		}
	}
	fmt.Fprintln(w.out, "绑定已保存。下一次唤醒生效。下面只读状态，不会开关设备。")
	return w.check(ctx, selected)
}
func (w wizard) check(ctx context.Context, c Catalog) error {
	h := Household{Catalog: c, CLI: w.cli}
	for _, r := range appliances {
		b, ok := c[r.key]
		if !ok {
			continue
		}
		for _, m := range metrics {
			if b.Properties[m.key] == "" {
				continue
			}
			deadline, cancel := context.WithTimeout(ctx, 8*time.Second)
			ans := h.Execute(deadline, Request{Op: "get", Target: r.key, Field: m.key})
			cancel()
			fmt.Fprintln(w.out, ans.Message)
			break
		}
	}
	return nil
}
func Setup() error {
	a, e := Local()
	if e != nil {
		return e
	}
	ctx, cancel := context.WithTimeout(context.Background(), 12*time.Minute)
	defer cancel()
	return (wizard{bufio.NewScanner(os.Stdin), os.Stdout, a}).run(ctx)
}
