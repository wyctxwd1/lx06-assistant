package main

import (
	"context"
	_ "embed"
	"encoding/json"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strings"
)

//go:embed prompt.txt
var prompt string

//go:embed capabilities.txt
var capabilities string

func actionTool(name, desc string, options []string) Obj {
	return Obj{"type": "function", "function": Obj{"name": name, "description": desc, "parameters": Obj{"type": "object", "properties": Obj{"action": Obj{"type": "string", "enum": options}}, "required": []string{"action"}, "additionalProperties": false}}}
}
func available(q string, in Input, required, allowSearch bool) []Obj {
	var tools []Obj
	if allowSearch && (required || !in.Native) {
		tools = append(tools, Obj{"type": "deepseek_web_search"})
	}
	if in.Native && !required {
		if (in.Spoken && in.Live) || (!in.Spoken && in.Propose) {
			tools = append(tools, deviceTool())
		}
		tools = append(tools, actionTool("read_router", "只读查询我家的主路由 MX8500 或 OpenWrt。router_memory 读内存和负载，router_disk 读磁盘和U盘，router_services 读默认路由、代理和网盘进程，health 看综合情况。不支持调参。", []string{"health", "router_memory", "router_disk", "router_services"}))
		if allowSearch {
			tools = append(tools, Obj{"type": "function", "function": Obj{"name": "search_public", "description": "需要实时或不确定的公开事实时调用。结合上下文给出独立、完整的公开查询问题，不能带个人或家庭信息。禁止和其他工具混用。", "parameters": Obj{"type": "object", "properties": Obj{"query": Obj{"type": "string"}}, "required": []string{"query"}, "additionalProperties": false}}})
		}
		tools = append(tools, actionTool("ask_xiaoai", "只读查询这台小爱音箱。clock 报时，volume 当前音量，status 内存与麦克风状态，overview 同时查前三项。night_mode 夜间模式，hourly_chime 整点报时开关，playback 播放器及响铃状态，services 红外、米家通信和原生语音等进程，audio_frontend 回声消除、人声检测等线程，firmware 本机型号和已安装版本。不能更改设置、查看私人日程或确认家电状态。", []string{"clock", "volume", "status", "overview", "night_mode", "hourly_chime", "playback", "services", "audio_frontend", "firmware"}))

	}
	return tools
}
func actionOf(call Call, tools []Obj) (string, error) {
	if call.Function.Name != "ask_xiaoai" && call.Function.Name != "read_router" && call.Function.Name != "deliberate" {
		return "", fmt.Errorf("无效的设备工具。")
	}
	var arg map[string]string
	if call.ID == "" || json.Unmarshal([]byte(call.Function.Arguments), &arg) != nil || len(arg) != 1 {
		return "", fmt.Errorf("无效的工具调用。")
	}
	for _, t := range tools {
		f, _ := t["function"].(Obj)
		if f != nil && f["name"] == call.Function.Name {
			enums := f["parameters"].(Obj)["properties"].(Obj)["action"].(Obj)["enum"].([]string)
			for _, v := range enums {
				if arg["action"] == v {
					return v, nil
				}
			}
		}
	}
	return "", fmt.Errorf("不支持这个操作。")
}

func publicQuestion(m Message, tools []Obj) (string, error) {
	var args map[string]string
	offered := false
	for _, t := range tools {
		f, _ := t["function"].(Obj)
		if f["name"] == "search_public" {
			offered = true
		}
	}
	if !offered || len(m.Calls) != 1 || len(m.Citations) != 0 || m.Calls[0].ID == "" || m.Calls[0].Function.Name != "search_public" || json.Unmarshal([]byte(m.Calls[0].Function.Arguments), &args) != nil || len(args) != 1 {
		return "", fmt.Errorf("联网和家庭操作应分开提问。")
	}
	q := strings.TrimSpace(args["query"])
	if q == "" || len([]rune(q)) > 200 || privateQuery(q) {
		return "", fmt.Errorf("查询不适合发送给搜索服务。")
	}
	return q, nil
}
func queryNative(ctx context.Context, a string) (string, error) {
	if runtime.GOOS != "darwin" {
		return "", fmt.Errorf("当前环境没有接入音箱。")
	}
	path, e := os.Executable()
	if e != nil {
		return "", e
	}
	d := filepath.Dir(path)
	cmd := exec.CommandContext(ctx, filepath.Join(d, ".venv/bin/python"), "-B", filepath.Join(d, "native.py"), a)
	out, e := cmd.Output()
	if e != nil || len(out) > 768 || len(out) == 0 {
		return "", fmt.Errorf("小爱没有返回有效读数，请检查音箱连接。")
	}
	return strings.TrimSpace(string(out)), nil
}

func includedByOverview(name string) bool {
	return name == "volume" || name == "status" || name == "clock"
}
