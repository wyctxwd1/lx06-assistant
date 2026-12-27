// Foreground LX06 speech router. The watcher receives only stock ASR.
// A separate bounded SSH session may stream audio after a matching AI wake.
// No network connections, config updates, or historical log export.
package main

import (
	"bufio"
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"os"
	"os/exec"
	"regexp"
	"strings"
	"time"
)

const logFile = "/tmp/mico_aivs_lab/instruction.log"

type event struct {
	Header struct {
		Dialog              string `json:"dialog_id"`
		ID, Namespace, Name string
	}
	Payload struct {
		Final   bool `json:"is_final"`
		Results []struct{ Text string }
	}
}
type turn struct {
	ID, Text, Speech        string
	Final, Native, Finished bool
}

var simple = regexp.MustCompile(`[\s，。？！、,.!?：:“”]+`)
var secrets = regexp.MustCompile(`(?i)验证码|密码|口令|密钥|秘钥|银行卡|身份证|支付|转账|家庭住址|手机号|电话号码|通讯录|token|cookie|sk-[a-z0-9_-]{8,}|([0-9]{1,3}\.){3}[0-9]{1,3}|[0-9]{7,}`)
var native = regexp.MustCompile(`开灯|关灯|开门|关门|锁门|开锁|解锁|打开|开启|关闭|关掉|启动|停止|暂停|继续播|继续放|关机|开机|重启|调大|调小|调高|调低|调亮|调暗|调到|调成|调至|设成|设置|设为|定个|闹钟|倒计时|定时|提醒我|播放|放首|放一首|放个|来一首|下一首|上一首|切歌|换台|音量|静音|大点声|小点声|声音大|声音小|打电话|拨打|接听|挂断|打给|发消息|蓝牙配对|米家场景|回家模式|离家模式|晚安模式|扫地|拉开|拉上|拉起|开始清扫|别放|别播|别响|亮一点|暗一点|冷一点|热一点`)
var appliance = regexp.MustCompile(`空调|电视|投影|机顶盒|风扇|洗衣机|净水器|窗帘|门锁|门铃|灯|插座|热水器|加湿器|净化器|机器人|扫地机|洗碗机|冰箱|浴霸|晾衣架|音响|摄像|蓝牙|温度|亮度|音乐|窗户|电源|米家`)
var question = regexp.MustCompile(`为什么|怎么回事|是什么|有什么|怎么选|如何|哪个|哪些|比较|分析|对比|原因|原理|介绍|推荐|解释|值得|区别|多少电|联网查|搜索|排查|查一下|怎么样|会不会|建议`)

// A status question is never itself a device instruction. The speaker still
// wins if it has already produced an operating directive for the same ID.
var reads = regexp.MustCompile(`开(着|了)(没(有)?|吗|么)|关(着|了)(没(有)?|吗|么)|是不是(还)?(开|关)|(?:什么|啥)状态|当前状态|查询状态|还在运行|在工作吗|开没开|关没关|温度多少|现在几度|现在多少度|湿度多少|有几个闹钟|闹钟有几个|亮度多少|(?:无线|[wW][iI][fF][iI])?(?:频段|信号强度)|(?:蓝牙|网关|儿童模式|音色|投放).{0,7}(?:开着吗|开了吗|关闭了吗|状态|在运行吗|开没开|启用了吗|有哪些|是哪|是多少)|(?:正在|用的|有哪些|什么).{0,6}音色|能查哪些|能控制哪些|支持哪些设备|绑定了哪些|查一下.{0,10}(状态|温度|湿度|电源|读数|音量)|有没有.{0,6}闹钟`)

var explanation = regexp.MustCompile(`^(请问|问问|帮我分析|给我解释下|你知道)?(为什么|为何|怎么|怎样|如何|什么是|介绍一下|能解释|教我)|原理是什么|为什么.*(不开|不行|不了)|音量(是|有)?多少|音量(是)?几(格|档)|还有多少内存`)

// Let the firmware finish a real device or media action once. Otherwise
// these conversational requests are eligible for the same tool planner as
// a follow-up. Never treat a mention of a device as an imperative by itself.
var mediaAsk = regexp.MustCompile(`听歌|听点|音乐|想听|播[放首点个一]|来一?首|来点|放[首点一歌些]|[给帮]我放|^放.+`)
var commentary = regexp.MustCompile(`怎么|为什么|为何|如何|什么意思|原理|不想|没心情|没想过|我没有|我不想|我不喜欢|讨厌|我只是|我觉得|我感觉|我在想|想和你|今天好|聊聊|能不能介绍|举个例子|假设|比如说|假如|焦虑|情绪|孤独|委屈|难过|好累|想哭|不开心|吐槽|想请教|开不了|无法播放|放不出来|好奇|推荐|写一|写个|写篇|帮我改|翻译|解释|讨论|我喜欢|说说|歌词|没听懂|讲讲|讲个|说个|讲一|讲故事|提醒我自己|教教我`)

func settle(t turn, elapsed time.Duration) string {
	c := classify(t.Text)
	if t.Native && c != "factory" {
		return "native"
	}
	if c != "ai" {
		return c
	}
	if mediaAsk.MatchString(t.Text) && !commentary.MatchString(t.Text) && !t.Finished && elapsed < 650*time.Millisecond {
		return "wait"
	}
	if elapsed < 140*time.Millisecond && t.Speech == "" {
		return "wait"
	}
	return c
}

func classify(t string) string {
	t = simple.ReplaceAllString(strings.TrimSpace(t), "")
	t = strings.TrimPrefix(t, "小爱同学")
	if t == "" || t == "小爱" || len([]rune(t)) > 450 || secrets.MatchString(t) {
		return "native"
	}
	switch t {
	case "回到原生小爱", "切回原生小爱", "恢复原生小爱", "退出智能助手", "回到原版小爱":
		return "factory"
	case "闭嘴", "别说了", "停", "停止", "停止回答", "退出对话", "不聊了", "结束对话", "换个话题":
		return "cancel"
	}
	// A question about a command need not be a command. Firmware events
	// that actually control a device take precedence in watch().
	if (strings.HasSuffix(t, "吗") || strings.HasSuffix(t, "没有")) && (strings.Contains(t, "在播放") || strings.Contains(t, "米家服务") || strings.Contains(t, "整点报时") || strings.Contains(t, "夜间模式")) && !strings.HasPrefix(t, "帮我") && !strings.HasPrefix(t, "请帮我") {
		return "ai"
	}
	if reads.MatchString(t) || explanation.MatchString(t) || commentary.MatchString(t) {
		return "ai"
	}
	if mediaAsk.MatchString(t) && !strings.Contains(t, "暂停") && !strings.Contains(t, "停止") && !strings.Contains(t, "继续") && !strings.Contains(t, "音量") && !strings.Contains(t, "下一首") && !strings.Contains(t, "上一首") {
		return "ai"
	}
	if native.MatchString(t) {
		return "native"
	}
	if appliance.MatchString(t) && !question.MatchString(t) {
		return "native"
	}
	if strings.HasPrefix(t, "放") || strings.HasPrefix(t, "给我放") || strings.HasPrefix(t, "帮我放") {
		return "native"
	}
	return "ai"
}
func snapshot(raw []byte) turn {
	var r turn
	for len(raw) > 0 {
		i := bytes.IndexByte(raw, '\n')
		if i < 0 {
			break
		}
		line := raw[:i]
		raw = raw[i+1:]
		var e event
		if json.Unmarshal(line, &e) != nil || e.Header.Dialog == "" {
			continue
		}
		h := e.Header
		if h.Namespace == "SpeechRecognizer" && h.Name == "RecognizeResult" {
			if r.ID != h.Dialog {
				r = turn{ID: h.Dialog}
			}
			if e.Payload.Final && len(e.Payload.Results) > 0 {
				r.Final = true
				r.Text = e.Payload.Results[0].Text
			}
		} else if r.ID != "" && r.ID == h.Dialog {
			switch h.Namespace {
			case "Dialog":
				if h.Name == "Finish" {
					r.Finished = true
				}
			case "SpeechSynthesizer":
				if h.Name == "Speak" {
					r.Speech = h.ID
				}
			case "MiotController", "DeviceControl", "AudioPlayer", "Alerts", "Phone", "PlaybackController", "Speaker", "Application", "TVController":
				r.Native = true
			}
		}
	}
	return r
}
func send(kind, id, text string) {
	b, _ := json.Marshal(map[string]string{"kind": kind, "id": id, "text": text})
	if _, e := fmt.Println(string(b)); e != nil {
		os.Exit(0)
	}
}
func command(name string, args ...string) []byte {
	ctx, cancel := context.WithTimeout(context.Background(), 800*time.Millisecond)
	defer cancel()
	b, e := exec.CommandContext(ctx, name, args...).Output()
	if e != nil {
		return nil
	}
	return bytes.TrimSpace(b)
}
func allowed() bool {
	if _, e := os.Stat("/tmp/mipns/mute"); !os.IsNotExist(e) {
		return false
	}
	return string(command("/usr/bin/voip_helper", "-e", "query")) == "idle"
}
func stopReply(t turn, sameWake string, attempt int) bool {
	if t.ID == "" || t.Speech == "" || t.Native || sameWake == "" || !allowed() || playerState() != speaking {
		return false
	}
	latest := read()
	if latest.ID != t.ID || latest.Speech != t.Speech || latest.Native || !noDecoder() || wake() != sameWake || !unmuted() {
		return false
	}
	// Never pause device audio in response to an unmatched event.
	if attempt == 0 {
		command("/bin/ubus", "-t", "1", "call", "mediaplayer", "player_play_operation", `{"action":"stop"}`)
	} else {
		command("/bin/ubus", "-t", "1", "call", "mediaplayer", "player_play_operation", `{"action":"pause","media":"common"}`)
	}
	return true
}
func read() turn {
	info, err := os.Stat(logFile)
	if err != nil || info.Size() > 256<<10 {
		return turn{}
	}
	b, e := os.ReadFile(logFile)
	if e != nil {
		return turn{}
	}
	return snapshot(b)
}

// An operation is a single hand-over of an existing wake. Once accepted,
// the watcher must never call stopReply again for the same dialog: otherwise
// an old TTS stop could race the newly requested music.
func grant(id, active, wakeAtStart, wakeNow string, latest turn) bool {
	return validID.MatchString(id) && id == active && id == latest.ID && latest.Final &&
		!latest.Native && (wakeAtStart == "" || wakeAtStart == wakeNow)
}
func watch() {
	// Mac lifetime lease. Without heartbeat, stop routing and release the
	// temporary audio overlay, including when the Mac sleeps or loses Wi-Fi.
	pulse := make(chan string, 12)
	go func() {
		defer close(pulse)
		r := bufio.NewScanner(os.Stdin)
		for r.Scan() {
			if r.Text() != "live" && !(strings.HasPrefix(r.Text(), "take ") && validID.MatchString(strings.TrimPrefix(r.Text(), "take "))) {
				return
			}
			pulse <- r.Text()
		}
	}()
	// Never replay the dialog that predates this watch.
	prev := read()
	done := map[string]bool{}
	if prev.ID != "" {
		done[prev.ID] = true
	}
	var mark, expires time.Time
	var active, wakeAtStart string
	var attempts int
	var retry time.Time
	var lastSize int64 = -1
	var lastWrite time.Time
	tick := time.NewTicker(50 * time.Millisecond)
	defer tick.Stop()
	until := time.Now().Add(9 * time.Second)
	heartbeat := time.Now()
	var t turn
	for now := range tick.C {
		select {
		case cmd, ok := <-pulse:
			if !ok {
				return
			}
			if cmd == "live" {
				until = now.Add(9 * time.Second)
			} else if strings.HasPrefix(cmd, "take ") {
				id := strings.TrimPrefix(cmd, "take ")
				if now.Before(until) && grant(id, active, wakeAtStart, wake(), read()) && allowed() {
					active = ""
					send("granted", id, "")
				} else {
					send("refused", id, "")
				}
			}
		default:
		}
		if now.After(until) {
			return
		}
		if now.Sub(heartbeat) > 3*time.Second {
			send("ping", "", "")
			heartbeat = now
		}
		st, e := os.Stat(logFile)
		if e != nil {
			continue
		}
		if st.Size() != lastSize || !st.ModTime().Equal(lastWrite) || now.Sub(lastWrite) < time.Second {
			t = read()
			lastSize = st.Size()
			lastWrite = st.ModTime()
		}
		if t.ID == "" {
			continue
		}
		if t.ID != prev.ID {
			if len(done) > 128 {
				done = map[string]bool{prev.ID: true}
			}
			prev = t
			active = ""
			mark = time.Time{}
			send("new", "", "")
		}
		if !t.Final {
			continue
		}
		if !done[t.ID] {
			if mark.IsZero() {
				mark = now
			}
			choice := settle(t, now.Sub(mark))
			if choice == "wait" {
				continue
			}
			done[t.ID] = true
			if choice == "ai" && allowed() {
				active = t.ID
				wakeAtStart = wake()
				attempts = 0
				retry = now
				expires = now.Add(4600 * time.Millisecond)
				send("ai", t.ID, t.Text)
			} else if choice == "factory" {
				send("factory", "", "")
				return
			} else if choice == "cancel" {
				send("cancel", "", "")
			} else {
				send("native", "", "")
			}
		}
		if active == t.ID && t.Native {
			active = ""
			send("native", "", "")
		}
		if active == t.ID && active != "" && !now.Before(retry) && now.Before(expires) && t.Speech != "" && attempts < 2 && stopReply(t, wakeAtStart, attempts) {
			attempts++
			retry = now.Add(200 * time.Millisecond)
			send("stop", t.ID, "")
		}
	}
}
func main() {
	if len(os.Args) == 3 && os.Args[1] == "duplex" {
		duplex(os.Args[2])
		return
	}
	if len(os.Args) == 2 && os.Args[1] == "check" {
		fmt.Print(classify("为什么冰会浮在水上"))
		return
	}
	if len(os.Args) != 2 || os.Args[1] != "trial" {
		return
	}
	if _, err := os.Stat(logFile); err != nil {
		return
	}
	send("ready", "", folderName())
	watch()
}
