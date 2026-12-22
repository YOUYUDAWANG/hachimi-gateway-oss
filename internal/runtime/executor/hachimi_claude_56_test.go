package executor

import (
	"strings"
	"testing"
)

func TestHachimiClaude56MatchesClaude55RequestShape(t *testing.T) {
	for _, line := range []string{"opus", "sonnet"} {
		want := claudeCodeCLIBetas([]byte(`{"model":"claude-`+line+`-5-5"}`), nil, true)
		for _, suffix := range []string{"", "[1m]"} {
			model := "claude-" + line + "-5-6" + suffix
			if got := claudeCodeCLIBetas([]byte(`{"model":"`+model+`"}`), nil, true); got != want {
				t.Fatalf("%s betas = %s, want %s", model, got, want)
			}
			if isClaudeSonnet5Model(model) {
				t.Fatalf("%s misdetected as Sonnet 5", model)
			}
			body := applyClaudePreservedThinkingBinding([]byte(`{"model":"` + model + `","messages":[{"role":"assistant","content":[{"type":"thinking","thinking":"","signature":"s"}]}]}`))
			if !strings.Contains(string(body), `"drop_block"`) {
				t.Fatalf("%s is missing the preserved-thinking binding: %s", model, body)
			}
		}
	}
}
