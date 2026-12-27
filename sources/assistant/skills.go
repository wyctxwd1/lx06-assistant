package main

import (
	"encoding/json"
	"fmt"
	"regexp"
	"strings"
	"unicode/utf8"
)

// Plans are data only. Triggering the speaker is the job of the current,
// uncancelled local turn, never of a model request or web-search response.
type Plan struct {
	Action string `json:"action"`
	Value  string `json:"value"`
}

var skillNames = []string{"play_music", "pause", "resume", "next", "previous", "stop_music", "quieter", "louder", "timer", "alarm", "tv_on", "tv_off", "living_light_on", "living_light_off", "ac_on", "ac_off"}

func deviceTool() Obj {
	return Obj{"type": "function", "function": Obj{
		"name":        "speaker_action",
		"description": "使用已连接的小爱音箱执行此刻明确的请求。想听歌、想播放音乐、来点轻音乐等直接选 play_music，不要先问歌名。没指定时 value 传空。点播时只传原话里的歌曲、歌手或风格。pause 暂停、resume 继续、next 下一首、previous 上一首、stop_music 停止音乐、quieter 和 louder 微调音量。timer 设倒计时、alarm 设一次性闹钟，value 只放原话中的时长或时间。还有开关客厅灯、电视和空调的操作。设备与闹钟由本地核对。其他动作 value 传空。一次一项。咨询、举例、否定、歌词、推荐、复述、闲聊、含糊感受都不操作。",
		"parameters":  Obj{"type": "object", "properties": Obj{"action": Obj{"type": "string", "enum": skillNames}, "value": Obj{"type": "string", "description": "播放的曲目/歌手/风格，闹钟时间，或倒计时时长。必须源自用户本句或明确指代的上一轮曲目。其他留空。"}}, "required": []string{"action"}, "additionalProperties": false}}}
}

// A title must actually have appeared in a music recommendation. Never
// execute a command, arbitrary text or a URL taken from a previous answer.
var titleInQuotes = regexp.MustCompile(`《([\p{Han}A-Za-z0-9 '·\-]{1,42})》`)
var referenceIndex = regexp.MustCompile(`第([一二三四五六七八九1-9])(?:首|个|曲)`)

func trackNames(text string) []string {
	var titles []string
	for _, m := range titleInQuotes.FindAllStringSubmatch(text, 9) {
		title := strings.TrimSpace(m[1])
		if title != "" && !sensitive.MatchString(title) && !has(title, "播放", "音量", "打开", "关闭", "闹钟", "开锁", "小爱同学", "指令") {
			titles = append(titles, title)
		}
	}
	return titles
}
func reference(q string) bool {
	return has(q, "这首", "那首", "这支", "那支", "刚才", "刚刚", "就它", "就这个", "推荐的", "就放这个", "最后一首") || referenceIndex.MatchString(q)
}
func trackReference(q string, prior []Turn) string {
	if len(prior) == 0 {
		return ""
	}
	last := prior[len(prior)-1]
	if last.Device != "" || !reference(q) {
		return ""
	}
	tracks := last.Tracks
	if n := referenceIndex.FindStringSubmatch(q); n != nil {
		i := strings.Index("123456789", n[1])
		if i < 0 {
			letters := "一二三四五六七八九"
			if pos := strings.Index(letters, n[1]); pos >= 0 {
				i = utf8.RuneCountInString(letters[:pos])
			}
		}
		if i >= 0 && i < len(tracks) {
			return tracks[i]
		}
		return ""
	}
	if len(tracks) > 0 && has(q, "最后一首") {
		return tracks[len(tracks)-1]
	}
	if len(tracks) == 1 {
		return tracks[0]
	}
	return ""
}
func speakerPlan(m Message, tools []Obj, in Input, history []Turn) (Result, error) {
	invalid := fmt.Errorf("这次没有执行设备操作。")
	if !in.Native || len(m.Calls) != 1 || len(m.Citations) != 0 || !((in.Spoken && in.Live) || (!in.Spoken && in.Propose)) {
		return Result{}, invalid
	}
	var offered bool
	for _, tool := range tools {
		f, _ := tool["function"].(Obj)
		if f["name"] == "speaker_action" {
			offered = true
		}
	}
	call := m.Calls[0]
	if !offered || call.ID == "" || call.Function.Name != "speaker_action" {
		return Result{}, invalid
	}
	var a map[string]string
	if json.Unmarshal([]byte(call.Function.Arguments), &a) != nil {
		return Result{}, invalid
	}
	for name := range a {
		if name != "action" && name != "value" {
			return Result{}, invalid
		}
	}
	p := Plan{Action: a["action"], Value: strings.TrimSpace(a["value"])}
	allowed := false
	for _, name := range skillNames {
		if p.Action == name {
			allowed = true
		}
	}
	if !allowed || utf8.RuneCountInString(p.Value) > 42 || sensitive.MatchString(p.Value) {
		return Result{}, invalid
	}
	switch p.Action {
	case "play_music":
		if p.Value == "随机" || p.Value == "随便" || p.Value == "音乐" || p.Value == "歌曲" || p.Value == "随机播放" {
			p.Value = ""
		}
		if reference(in.Text) && (p.Value == "" || !strings.Contains(in.Text, p.Value) || reference(p.Value)) {
			p.Value = trackReference(in.Text, history)
			if p.Value == "" {
				return Result{Answer: "你指的是哪首？", Source: "音乐"}, nil
			}
		} else if p.Value != "" && !strings.Contains(in.Text, p.Value) {
			return Result{Answer: "想听哪首？", Source: "音乐"}, nil
		} else if p.Value == "" {
			if names := trackNames(in.Text); len(names) == 1 {
				p.Value = names[0]
			}
		}
	case "timer", "alarm":
		if p.Value == "" || !strings.Contains(in.Text, p.Value) {
			return Result{Answer: "具体想定在什么时候？", Source: "时间确认"}, nil
		}
	default:
		if p.Value != "" {
			return Result{}, invalid
		}
	}
	return Result{Operation: &p, Source: "DeepSeek · 音箱工具"}, nil
}
