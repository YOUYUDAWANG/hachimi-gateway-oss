package handlers

import (
	"errors"
	"net/http"
	"os"
	"path/filepath"
	"testing"

	"github.com/MoeForge/moego/ojson"
	"github.com/router-for-me/CLIProxyAPI/v8/internal/interfaces"
	"github.com/router-for-me/CLIProxyAPI/v8/internal/slots"
)

func TestRewritePayloadModelAndFallbackPolicy(t *testing.T) {
	raw := []byte(`{"model":"slot/alice-chat","messages":[{"role":"user","content":"hi"}]}`)
	out := rewritePayloadModel(raw, "grok-4.7")
	if got := ojson.GetBytesNoCopy(out, "model").String(); got != "grok-4.7" {
		t.Fatalf("rewritten model = %q, want grok-4.7", got)
	}
	if got := ojson.GetBytesNoCopy(out, "messages.0.content").String(); got != "hi" {
		t.Fatalf("message content altered: %q", got)
	}

	// Fallback-eligible errors
	for _, errMsg := range []*interfaces.ErrorMessage{
		{StatusCode: http.StatusBadRequest, Error: errors.New(`{"error":{"code":"model_not_found","message":"unknown provider for model foo"}}`)},
		{StatusCode: http.StatusForbidden, Error: errors.New("TOS_VIOLATION")},
		{StatusCode: http.StatusTooManyRequests, Error: errors.New("rate limit")},
		{StatusCode: http.StatusServiceUnavailable, Error: errors.New("no auth")},
		{StatusCode: http.StatusBadGateway, Error: errors.New("upstream 502")},
	} {
		if !shouldFallbackSlotError(errMsg) {
			t.Fatalf("expected fallback for %+v", errMsg)
		}
	}

	// Non-fallback client validation error
	clientErr := &interfaces.ErrorMessage{StatusCode: http.StatusBadRequest, Error: errors.New("invalid temperature value")}
	if shouldFallbackSlotError(clientErr) {
		t.Fatalf("should not fallback on ordinary 400 validation error")
	}
}

func TestAppendSlotModelsAndHeaders(t *testing.T) {
	dir := t.TempDir()
	path := filepath.Join(dir, "model-slots.json")
	slots.SetFilePathForTest(path)
	t.Cleanup(func() { slots.SetFilePathForTest("") })

	content := `{"version":1,"slots":{"slot/test-chat":{"id":"slot/test-chat","model":"grok-4.7","fallbacks":["claude-sonnet-5-5"],"enabled":true,"updated_at":1795540000000}}}`
	if err := os.WriteFile(path, []byte(content), 0o600); err != nil {
		t.Fatalf("write slots file: %v", err)
	}
	slots.ResetCacheForTest()

	base := []map[string]any{{"id": "grok-4.7", "object": "model", "owned_by": "xai"}}
	got := AppendSlotModels(base)
	if len(got) != 2 {
		t.Fatalf("AppendSlotModels len = %d, want 2", len(got))
	}
	if got[1]["id"] != "slot/test-chat" || got[1]["owned_by"] != "hachimi-slot" {
		t.Fatalf("slot entry = %+v, want slot/test-chat owned_by hachimi-slot", got[1])
	}

	h := decorateSlotResponseHeaders(nil, "slot/test-chat", "claude-sonnet-5-5", "grok-4.7")
	if h.Get("X-HG-Slot") != "slot/test-chat" || h.Get("X-HG-Resolved-Model") != "claude-sonnet-5-5" || h.Get("X-HG-Fallback-From") != "grok-4.7" {
		t.Fatalf("unexpected slot headers: %+v", h)
	}
}
