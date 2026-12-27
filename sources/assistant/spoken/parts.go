package spoken

import "strings"

// Keep the first audible thought short, then group complete sentences so
// that later decoder switches don't break up every clause. At most two files
// coexist regardless of the total number of parts.
func Parts(text string) []string {
	r := []rune(strings.TrimSpace(text))
	var out []string
	for len(r) > 0 {
		first := len(out) == 0
		target, maxLen := 54, 78
		if first {
			target, maxLen = 23, 34
		}
		if len(r) <= maxLen+5 {
			break
		}
		sentence, phrase, split := 0, 0, 0
		depth := 0
		for i, b := range r {
			if i >= maxLen || len(r)-i < 10 {
				break
			}
			switch b {
			case '“', '「', '《', '（', '【', '『':
				depth++
			case '”', '」', '》', '）', '】', '』':
				if depth > 0 {
					depth--
				}
			}
			if depth > 0 || i < 8 {
				continue
			}
			if strings.ContainsRune("。？！；!?…", b) {
				sentence = i + 1
				if first || sentence >= target {
					break
				}
			} else if i < target && strings.ContainsRune("，,、", b) && !(b == ',' && r[i-1] >= '0' && r[i-1] <= '9') {
				phrase = i + 1
			}
		}
		split = sentence
		if split == 0 || (!first && split < 24 && phrase > split+10) || (first && split > target+5 && phrase >= 11) {
			split = phrase
		}
		if split == 0 {
			// Don't split inside quoted material or a number. An overlong
			// unpunctuated answer can continue on a later safe boundary.
			for i, b := range r {
				if i < maxLen {
					continue
				}
				if len(r)-i < 10 {
					break
				}
				switch b {
				case '“', '「', '《', '（', '【', '『':
					depth++
				case '”', '」', '》', '）', '】', '』':
					if depth > 0 {
						depth--
					}
				}
				if depth == 0 && strings.ContainsRune("。？！；!?…，", b) {
					split = i + 1
					break
				}
			}
		}
		if split == 0 {
			if len(r) <= 136 {
				break
			}
			split = 90
		}
		out = append(out, string(r[:split]))
		r = r[split:]
	}
	if len(r) > 0 {
		out = append(out, string(r))
	}
	return out
}
