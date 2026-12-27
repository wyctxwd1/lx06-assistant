package main

import (
	"strings"
	"testing"
)

func TestLongTurnUsesBoundedClauses(t *testing.T) {
	for _, text := range []string{strings.Repeat("接下来我们沿江边走一段路。", 22), strings.Repeat("甲", 298)} {
		chunks := parts(text)
		if len(chunks) < 3 || strings.Join(chunks, "") != text {
			t.Fatalf("lost words: %q", chunks)
		}
		for _, p := range chunks {
			if len([]rune(p)) > 136 {
				t.Fatalf("long clip %d", len([]rune(p)))
			}
		}
	}
}
