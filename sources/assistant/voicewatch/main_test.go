package main

import (
	"strings"
	"testing"
)

func TestRouting(t *testing.T) {
	for k, qs := range map[string][]string{
		"ai":     {"播放周杰伦的歌", "来首轻音乐", "音乐怎么播放", "我今天没心情听音乐", "我想听歌", "放轻松一点", "我觉得压力好大", "不想打开电视", "为什么天空是蓝色的", "小爱同学，为什么冰会浮在水上", "三加五等于几", "讲个冷笑话", "电视为什么这么卡", "空调制热的原理是什么", "帮我分析一下", "今天天气怎么样", "现在几点了", "最近有什么好电影", "你再说短一点", "帮我查最近的新闻"},
		"native": {"打开电视", "帮我把灯关了", "电视开机", "空调二十六度", "关灯", "扫地机器人回去充电", "设置明早八点的闹钟", "提醒我去取快递", "下一首", "家里的WiFi密码是什么", "音量调小", "我家的摄像头", "把空调调到26度", "开一下客厅的灯", "五分钟后提醒我关窗"},
		"cancel": {"别说了", "停止回答", "换个话题", "闭嘴"},
	} {
		for _, q := range qs {
			if got := classify(q); got != k {
				t.Errorf("%s => %s", q, got)
			}
		}
	}
}
func TestFrame(t *testing.T) {
	asr := "{\"header\":{\"name\":\"RecognizeResult\",\"namespace\":\"SpeechRecognizer\",\"dialog_id\":\"d1\"},\"payload\":{\"is_final\":true,\"results\":[{\"text\":\"为什么\"}]}}\n"
	speech := "{\"header\":{\"name\":\"Speak\",\"namespace\":\"SpeechSynthesizer\",\"dialog_id\":\"d1\",\"id\":\"s1\"}}\n"
	if snapshot([]byte(asr+speech)).Speech != "s1" || snapshot([]byte(asr+strings.Replace(speech, "d1", "d2", 1))).Speech != "" {
		t.Fatal("dialog guard")
	}
	if snapshot([]byte(asr+strings.Replace(speech, "SpeechSynthesizer", "DeviceControl", 1))).Native != true {
		t.Fatal("device control")
	}
	if snapshot([]byte(asr+speech+strings.Replace(asr, "d1", "d2", 1))).Speech != "" {
		t.Fatal("new request")
	}
	if snapshot([]byte(asr[:len(asr)-1])).Final {
		t.Fatal("partial line")
	}
}

func TestFollowUpIntent(t *testing.T) {
	for _, q := range []string{"为什么空调打不开", "如何设置闹钟", "现在音量是多少", "怎么打开电视", "那如果再加三呢"} {
		if classify(q) != "ai" {
			t.Error(q)
		}
	}
	for _, q := range []string{"如何修改我的密码", "请帮我打开电视", "声音调大一点", "帮我设置闹钟"} {
		if classify(q) != "native" {
			t.Error(q)
		}
	}
}

func TestSpeakerReadouts(t *testing.T) {
	for _, q := range []string{"它现在有在播放吗", "这台音箱的红外和米家服务还在运行吗", "夜间模式已开启吗", "整点报时关闭了吗", "那回声消除和人声检测呢", "我的音箱现在是什么固件版本"} {
		if classify(q) != "ai" {
			t.Error(q)
		}
	}
	for _, q := range []string{"帮我打开整点报时", "关闭夜间模式", "暂停播放", "帮我把夜间模式关掉可以吗"} {
		if classify(q) != "native" {
			t.Error(q)
		}
	}
}
