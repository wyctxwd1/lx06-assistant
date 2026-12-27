package main

import (
	"net"
	"net/url"
	"regexp"
	"strings"
)

// Only show links from structured search annotations. Do not turn model text
// into destinations. No URL is fetched or opened by this component.
var domain = regexp.MustCompile(`^(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,30}$`)
var linkMarkdown = regexp.MustCompile(`\[([^\]\n]{0,150})\]\(https?://[^\s)]+\)`)
var leftover = regexp.MustCompile(`^(?:(?:\d+[.、]\s*)?(?:[\p{Han}A-Za-z0-9 ._-]{0,45})?(?:来源|相关链接|原文|官网|入口|网址|参考资料|参考链接|更多信息|链接|详见|详情|文档|参考|出处)[：:]?|[：:()（）\[\]【】.。·\s-]+)$`)

func publicSources(a []Annotation) (hosts, links []string) {
	seen := map[string]bool{}
	for _, x := range a {
		raw := x.Cite.URL
		if len(raw) > 600 || sensitive.MatchString(raw) || strings.ContainsAny(raw, "\\\t\r\n ") {
			continue
		}
		u, err := url.Parse(raw)
		if err != nil || u.Scheme != "https" || u.User != nil || (u.Port() != "" && u.Port() != "443") {
			continue
		}
		host := strings.ToLower(u.Hostname())
		if len(host) > 253 || !domain.MatchString(host) || net.ParseIP(host) != nil || seen[host] {
			continue
		}
		switch host[strings.LastIndexByte(host, '.')+1:] {
		case "local", "internal", "localhost", "home", "lan", "localdomain", "arpa", "corp", "invalid", "onion", "alt", "test":
			continue
		}
		seen[host] = true
		hosts = append(hosts, host)
		links = append(links, u.String())
		if len(links) == 3 {
			break
		}
	}
	return
}

func speakable(text string, web bool) string {
	text = linkMarkdown.ReplaceAllString(dialogueText(text), "$1")
	text = strings.NewReplacer("**", "", "\u0060", "", "##", "").Replace(urlMark.ReplaceAllString(text, ""))
	if web {
		var lines []string
		for _, line := range strings.Split(text, "\n") {
			line = strings.TrimSpace(line)
			if line != "" && !leftover.MatchString(line) {
				lines = append(lines, line)
			}
		}
		text = strings.Join(lines, "\n")
	}
	return trim(text, 800)
}
