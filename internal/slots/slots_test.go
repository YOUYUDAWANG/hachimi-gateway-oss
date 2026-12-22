package slots

import (
	"os"
	"path/filepath"
	"testing"
)

func TestResolveCandidatesAndHotReload(t *testing.T) {
	dir := t.TempDir()
	path := filepath.Join(dir, "model-slots.json")
	SetFilePathForTest(path)
	t.Cleanup(func() { SetFilePathForTest("") })

	// Missing file should gracefully report no match.
	if _, _, ok := ResolveCandidates("slot/alice-chat"); ok {
		t.Fatalf("expected no match when slots file does not exist")
	}

	content := `{
		"version": 1,
		"slots": {
			"slot/alice-chat": {
				"id": "slot/alice-chat",
				"system": "爱丽丝",
				"label": "QQ 主对话",
				"model": "gcp-gemini-3.8-flash",
				"fallbacks": ["grok-4.7", "slot/disabled-one", "grok-4.7", "gpt-6.1-terra"],
				"enabled": true
			},
			"slot/disabled-one": {
				"id": "slot/disabled-one",
				"model": "claude-sonnet-5-5",
				"enabled": false
			}
		}
	}`
	if err := os.WriteFile(path, []byte(content), 0o600); err != nil {
		t.Fatalf("write slots file: %v", err)
	}
	ResetCacheForTest()

	slotID, candidates, ok := ResolveCandidates("SLOT/ALICE-CHAT")
	if !ok {
		t.Fatalf("expected case-insensitive match for slot/alice-chat")
	}
	if slotID != "slot/alice-chat" {
		t.Fatalf("slotID = %q, want slot/alice-chat", slotID)
	}
	want := []string{"gcp-gemini-3.8-flash", "grok-4.7", "gpt-6.1-terra"}
	if len(candidates) != len(want) {
		t.Fatalf("candidates = %v, want %v", candidates, want)
	}
	for i := range want {
		if candidates[i] != want[i] {
			t.Fatalf("candidates[%d] = %q, want %q", i, candidates[i], want[i])
		}
	}

	if _, _, ok := ResolveCandidates("slot/disabled-one"); ok {
		t.Fatalf("disabled slot must not resolve")
	}

	enabled := ListEnabled()
	if len(enabled) != 1 || enabled[0].ID != "slot/alice-chat" {
		t.Fatalf("ListEnabled() = %+v, want only slot/alice-chat", enabled)
	}

	// Update file and verify reload.
	updated := `{"version":1,"slots":{"slot/alice-chat":{"id":"slot/alice-chat","model":"claude-sonnet-5-5","enabled":true}}}`
	if err := os.WriteFile(path, []byte(updated), 0o600); err != nil {
		t.Fatalf("rewrite slots file: %v", err)
	}
	ResetCacheForTest()
	_, primary, ok := ResolvePrimary("slot/alice-chat")
	if !ok || primary != "claude-sonnet-5-5" {
		t.Fatalf("ResolvePrimary after reload = (%q, %v), want (claude-sonnet-5-5, true)", primary, ok)
	}
}
