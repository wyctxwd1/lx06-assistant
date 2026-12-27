// LX06 text-only core. Single request, JSON stdin/stdout. No listening socket.
package main

import (
	"context"
	"encoding/json"
	"fmt"
	"io"
	"lx06.home/assistant/home"
	"os"
	"path/filepath"
	"regexp"
	"strings"
	"time"
)

type Input struct {
	Step    *AgentStep
	State   *Book
	Live    bool
	Spoken  bool
	Native  bool
	Propose bool
	Text    string
	Memory  bool
	Speaker string
	Mode    string
}
type Result struct {
	Calls     []AgentCall `json:"calls,omitempty"`
	Links     []string    `json:"links,omitempty"`
	Operation *Plan       `json:"operation,omitempty"`
	State     *Book       `json:"state,omitempty"`
	Forget    bool        `json:"forget,omitempty"`
	Answer    string      `json:"answer"`
	Topic     string      `json:"topic,omitempty"`
	Source    string      `json:"source,omitempty"`
	Error     string      `json:"error,omitempty"`
}
type Turn struct {
	Q, A        string
	Device      string   `json:",omitempty"`
	Interrupted bool     `json:",omitempty"`
	Tracks      []string `json:",omitempty"`
	Draft       bool     `json:",omitempty"`
}
type Conversation struct {
	Name  string
	At    int64
	Turns []Turn
}
type Book struct {
	Active string
	Topics []Conversation
	Notes  []string
}

func trim(s string, n int) string {
	r := []rune(strings.TrimSpace(s))
	if len(r) > n {
		return string(r[:n])
	}
	return string(r)
}
func has(s string, words ...string) bool {
	for _, w := range words {
		if strings.Contains(s, w) {
			return true
		}
	}
	return false
}
func strip(s string, prefixes ...string) string {
	for _, p := range prefixes {
		if strings.HasPrefix(s, p) {
			return strings.Trim(strings.TrimPrefix(s, p), " ，,。：:!?！？")
		}
	}
	return ""
}

var sensitive = regexp.MustCompile("(?i)密码|口令|密钥|秘钥|住址|身份证|验证码|token|cookie|sk-[a-z0-9_-]{8,}|(\\d{1,3}\\.){3}\\d{1,3}|1[3-9][0-9]{9}")

func (b *Book) find(name string) *Conversation {
	for i := range b.Topics {
		if b.Topics[i].Name == name {
			return &b.Topics[i]
		}
	}
	return nil
}
func (b *Book) prune(now int64) {
	keep := []Conversation{}
	for _, t := range b.Topics {
		if now-t.At < 7*86400 {
			keep = append(keep, t)
		}
	}
	b.Topics = keep
	if t := b.find(b.Active); t == nil || now-t.At > 900 {
		b.Active = ""
	}
}
func (b *Book) record(c Conversation, q, a string) {
	c.Turns = append(c.Turns, Turn{Q: trim(q, 500), A: trim(a, 800)})
	if len(c.Turns) > 10 {
		c.Turns = c.Turns[len(c.Turns)-10:]
	}
	c.At = time.Now().Unix()
	t := []Conversation{c}
	for _, prev := range b.Topics {
		if prev.Name != c.Name && len(t) < 8 {
			t = append(t, prev)
		}
	}
	b.Active = c.Name
	b.Topics = t
}
func (b *Book) local(q string) (string, bool) {
	switch q {
	case "结束对话", "退出对话", "不聊了", "停止", "别说了", "换个话题", "新对话", "新话题":
		b.Active = ""
		return "已结束这个话题。", true
	case "清除所有话题", "清空对话":
		b.Topics = nil
		b.Active = ""
		return "已清空所有话题，保留明确记住的偏好。", true
	case "忘掉所有偏好", "清空偏好":
		b.Notes = nil
		return "已清空偏好，话题仍保留。", true
	case "清除记忆":
		b.Notes = nil
		b.Topics = nil
		b.Active = ""
		return "已清空偏好和对话记录。", true
	case "有哪些话题", "话题列表", "列出话题":
		var a []string
		for _, t := range b.Topics {
			a = append(a, t.Name)
		}
		if len(a) == 0 {
			return "暂时没有已保存的话题。", true
		}
		return "有这些话题：" + strings.Join(a, "、"), true
	case "你记得什么", "查看偏好", "你记住了什么":
		if len(b.Notes) == 0 {
			return "还没有保存偏好。", true
		}
		return "已记住：" + strings.Join(b.Notes, "。"), true
	}
	if name := strip(q, "继续话题", "切换到", "回到话题"); name != "" {
		if t := b.find(name); t != nil {
			b.Active = t.Name
			t.At = time.Now().Unix()
			return "继续聊" + t.Name + "。", true
		}
		return "没有这个话题，可以说“有哪些话题”。", true
	}
	if name := strip(q, "新建话题", "新话题叫", "新话题"); name != "" {
		name = trim(name, 18)
		if b.find(name) != nil {
			return "这个话题已存在，请说继续话题加名称。", true
		}
		b.Topics = append([]Conversation{{Name: name, At: time.Now().Unix()}}, b.Topics...)
		if len(b.Topics) > 8 {
			b.Topics = b.Topics[:8]
		}
		b.Active = name
		return "新话题，" + name + "。", true
	}
	if n := strip(q, "请记住", "记住"); n != "" {
		if len([]rune(n)) > 64 {
			return "请用六十四字以内描述家庭偏好。", true
		}
		for _, old := range b.Notes {
			if old == n {
				return "已经记下了。", true
			}
		}
		if len(b.Notes) >= 12 {
			return "偏好已满，可以先删除一些。", true
		}
		b.Notes = append(b.Notes, n)
		return "好，已记下这条家庭偏好。", true
	}
	if n := strip(q, "忘掉偏好", "忘记偏好", "忘掉 ", "忘记 "); n != "" {
		for i, old := range b.Notes {
			if old == n {
				b.Notes = append(b.Notes[:i], b.Notes[i+1:]...)
				return "已从偏好中移除。历史话题可另行清空。", true
			}
		}
		return "没有完全匹配的偏好，请先查看偏好。", true
	}
	return "", false
}
func (b *Book) run(ctx context.Context, in Input, client *Cloud) (Result, error) {
	q := strings.TrimSpace(in.Text)
	if q == "" || len([]rune(q)) > 500 {
		return Result{}, fmt.Errorf("请输入一到五百字的问题。")
	}
	if sensitive.MatchString(q) {
		return Result{}, fmt.Errorf("疑似包含敏感信息，未发送也未保存。")
	}
	plain := strings.Trim(q, " \n！？?！。.")
	if in.Memory {
		if a, ok := b.local(plain); ok {
			erase := plain == "清空对话" || plain == "清除所有话题" || plain == "清除记忆"
			if in.Spoken && in.Live && strings.Contains(a, "家庭偏好") {
				a = "好，这次聊天我会记得。"
			}
			return Result{Answer: a, Topic: b.Active, Forget: erase, Source: "本地记忆"}, nil
		}
	} else if _, ok := new(Book).local(plain); ok {
		return Result{Answer: "当前为临时模式，如需管理话题或偏好，请开启话题记忆。"}, nil
	}
	c := Conversation{Name: trim(plain, 14)}
	if prev := b.find(b.Active); prev != nil && in.Memory {
		c = *prev
	}
	if in.Memory && b.Active != "" {
		c.Name = b.Active
	}
	if in.Memory && b.Active == "" && b.find(c.Name) != nil {
		base := c.Name
		for i := 2; b.find(c.Name) != nil; i++ {
			c.Name = fmt.Sprintf("%s%d", base, i)
		}
	}
	if !in.Memory {
		b.Notes = nil
	}
	r, err := client.answer(ctx, q, c.Turns, b.Notes, in)
	if err == nil && in.Memory && r.Operation == nil && !sensitive.MatchString(r.Answer) {
		if has(r.Source, "只读查询", "原生小爱 ", "主路由数据不可用") {
			device := "speaker"
			if has(r.Source, "router_", "health", "主路由数据不可用") {
				device = "router"
			}
			b.record(c, q, "")
			last := &b.Topics[0].Turns[len(b.Topics[0].Turns)-1]
			last.Device = device
		} else {
			b.record(c, q, r.Answer)
			list := b.Topics[0].Turns
			list[len(list)-1].Draft = composing(q, c.Turns)
			if !has(r.Source, "网页来源") && has(q, "歌", "音乐", "古典乐", "钢琴曲", "乐曲", "好听", "曲子", "纯音", "乐队", "来几首", "一首", "两首", "几首", "三首", "推荐首") {
				turns := b.Topics[0].Turns
				turns[len(turns)-1].Tracks = trackNames(r.Answer)
			}
		}
		r.Topic = b.Active
	}
	return r, err
}
func save(dir string, b *Book) error {
	tmp, err := os.CreateTemp(dir, ".session-")
	if err != nil {
		return err
	}
	defer os.Remove(tmp.Name())
	err = json.NewEncoder(tmp).Encode(b)
	if e := tmp.Close(); err == nil {
		err = e
	}
	if err != nil {
		return err
	}
	return os.Rename(tmp.Name(), filepath.Join(dir, "topics.json"))
}
func serve() (Result, error) {
	var in Input
	if json.NewDecoder(io.LimitReader(os.Stdin, 1<<20)).Decode(&in) != nil {
		return Result{}, fmt.Errorf("请求格式有误")
	}
	dir := os.Getenv("LX06_HOME")
	if dir == "" {
		home, err := os.UserHomeDir()
		if err != nil {
			return Result{}, err
		}
		dir = filepath.Join(home, ".config", "lx06-home")
	}
	book := new(Book)
	live := in.Memory && in.Live && in.Spoken
	if live {
		if in.State != nil {
			book = in.State
		}
		book.prune(time.Now().Unix())
	} else if in.Memory {
		if err := os.MkdirAll(dir, 0700); err != nil {
			return Result{}, err
		}
		path := filepath.Join(dir, "topics.json")
		if raw, err := os.ReadFile(path); err == nil {
			if len(raw) > 1024*1024 || json.Unmarshal(raw, book) != nil {
				return Result{}, fmt.Errorf("话题文件异常，未覆盖")
			}
		} else if !os.IsNotExist(err) {
			return Result{}, err
		}
		book.prune(time.Now().Unix())
	}
	keys := os.Getenv("LX06_KEYS")
	if keys == "" {
		keys = dir
	}
	client := &Cloud{dir: keys}
	ctx, cancel := context.WithTimeout(context.Background(), 24*time.Second)
	defer cancel()
	if in.Step != nil {
		return client.step(ctx, in.Step)
	}
	r, err := book.run(ctx, in, client)
	if err == nil && live {
		r.State = book
	} else if err == nil && in.Memory {
		err = save(dir, book)
	}
	return r, err
}
func main() {
	if os.Getenv("TZ") == "CST-8" {
		time.Local = time.FixedZone("CST", 8*3600)
	}
	if len(os.Args) == 2 {
		switch os.Args[1] {
		case "--session":
			if dir := os.Getenv("LX06_KEYS"); dir != "" {
				_ = (&Cloud{dir: dir}).gateway(os.Stdin)
			}
			return
		case "--speech":
			runSpeech()
			return
		case "--home":
			home.Serve(os.Stdin, os.Stdout)
			return
		case "--home-setup":
			if e := home.Setup(); e != nil {
				fmt.Fprintln(os.Stderr, "连接没有完成。请核对网络、授权和设备清单。")
				os.Exit(1)
			}
			return
		}
	}

	if len(os.Args) == 2 && os.Args[1] == "--voice" {
		runWorker()
		return
	}
	r, err := serve()
	if err != nil {
		r = Result{Error: err.Error()}
	}
	json.NewEncoder(os.Stdout).Encode(r)
}
