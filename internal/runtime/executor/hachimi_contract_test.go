package executor

import (
	"context"
	"encoding/json"
	"io"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"

	"github.com/router-for-me/CLIProxyAPI/v8/internal/buildinfo"
	"github.com/router-for-me/CLIProxyAPI/v8/internal/config"
	cliproxyauth "github.com/router-for-me/CLIProxyAPI/v8/sdk/cliproxy/auth"
	cliproxyexecutor "github.com/router-for-me/CLIProxyAPI/v8/sdk/cliproxy/executor"
	sdktranslator "github.com/router-for-me/CLIProxyAPI/v8/sdk/translator"
)

// Synthetic credentials and a loopback-only transport prevent real upstream calls.
func TestHachimiRequestContract(t *testing.T) {
	var captures []map[string]any
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		body, err := io.ReadAll(r.Body)
		if err != nil {
			t.Error(err)
			return
		}
		var payload any
		if err := json.Unmarshal(body, &payload); err != nil {
			t.Error(err)
			return
		}
		headers := r.Header.Clone()
		headers.Del("Authorization")
		captures = append(captures, map[string]any{"headers": headers, "body": payload})
		w.Header().Set("Content-Type", "text/event-stream")
		_, _ = io.WriteString(w, "data: {\"response\":{\"candidates\":[{\"content\":{\"role\":\"model\",\"parts\":[{\"text\":\"ok\"}]},\"finishReason\":\"STOP\"}],\"usageMetadata\":{\"promptTokenCount\":1,\"candidatesTokenCount\":1,\"totalTokenCount\":2}}}\n\n")
	}))
	defer server.Close()
	ctx := context.WithValue(context.Background(), "cliproxy.roundtripper", roundTripperFunc(func(r *http.Request) (*http.Response, error) {
		if r.URL.Scheme+"://"+r.URL.Host != server.URL {
			t.Errorf("blocked nonlocal request: %s", r.URL.Host)
			return nil, context.Canceled
		}
		return http.DefaultTransport.RoundTrip(r)
	}))
	auth := &cliproxyauth.Auth{ID: "local-audit", Provider: "antigravity", Attributes: map[string]string{"base_url": server.URL}, Metadata: map[string]any{"access_token": "synthetic-token", "project_id": "synthetic-project", "expired": time.Now().Add(time.Hour).Format(time.RFC3339)}}
	executor := NewAntigravityExecutor(&config.Config{})
	payload := []byte(`{"systemInstruction":{"parts":[{"text":"Synthetic companion. Preserve this identity."}]},"contents":[{"role":"user","parts":[{"text":"Describe this image, then call Bash."},{"inlineData":{"mimeType":"image/png","data":"aGVsbG8="}}]}],"tools":[{"functionDeclarations":[{"name":"Bash","description":"Synthetic tool","parameters":{"type":"object","properties":{"command":{"type":"string"}},"required":["command"]}}]}],"generationConfig":{"temperature":0.3,"thinkingConfig":{"thinkingBudget":1024,"includeThoughts":true}}}`)
	start := time.Now()
	for i := 0; i < 3; i++ {
		result, err := executor.ExecuteStream(ctx, auth, cliproxyexecutor.Request{Model: "gemini-2.5-flash", Payload: payload}, cliproxyexecutor.Options{SourceFormat: sdktranslator.FormatGemini, ResponseFormat: sdktranslator.FormatGemini, Stream: true, Headers: http.Header{"User-Agent": {"private-client-marker"}, "X-Stainless-Os": {"private-os-marker"}, "X-Internal-Debug": {"private-debug-marker"}}})
		if err != nil {
			t.Fatal(err)
		}
		for chunk := range result.Chunks {
			if chunk.Err != nil {
				t.Fatal(chunk.Err)
			}
		}
	}
	if len(captures) != 3 {
		t.Fatalf("capture count %d", len(captures))
	}
	claudeHeaders := map[string]any{}
	for _, tc := range []struct {
		name    string
		headers http.Header
	}{{"no_caller_ua", nil}, {"caller_ua", http.Header{"User-Agent": {"synthetic-own-client/1.0"}}}} {
		r, _ := http.NewRequest(http.MethodPost, "https://api.anthropic.com/v1/messages", nil)
		if err := applyClaudeHeaders(r, nil, "synthetic-api-key", false, nil, []byte(`{"model":"claude-synthetic","messages":[]}`), &config.Config{}, tc.headers, false); err != nil {
			t.Fatal(err)
		}
		r.Header.Del("X-Api-Key")
		r.Header.Del("Authorization")
		claudeHeaders[tc.name] = r.Header
	}
	data, err := json.MarshalIndent(map[string]any{"requests": captures, "three_requests_elapsed_ms": time.Since(start).Milliseconds(), "claude_headers": claudeHeaders}, "", "  ")
	if err != nil {
		t.Fatal(err)
	}
	if strings.Contains(string(data), "private-debug-marker") {
		t.Fatal("internal header leaked")
	}
	// Verify core Hachimi behavioral invariants instead of brittle byte-for-byte upstream snapshots
	// so legitimate upstream Antigravity protocol/UA upgrades do not break automatic core tracking.
	for i, capReq := range captures {
		bodyMap, _ := capReq["body"].(map[string]any)
		inner, _ := bodyMap["request"].(map[string]any)
		rawInner, _ := json.Marshal(inner)
		text := string(rawInner)
		for _, wantSubstr := range []string{
			"Synthetic companion. Preserve this identity.",
			"Describe this image, then call Bash.",
			`"name":"Bash"`,
			`"data":"aGVsbG8="`,
			`"thinkingBudget":1024`,
		} {
			if !strings.Contains(text, wantSubstr) {
				t.Fatalf("capture[%d] missing preserved payload fragment %q", i, wantSubstr)
			}
		}
		if strings.Contains(text, "CLIProxyAPI") {
			t.Fatalf("capture[%d] leaked upstream branding in payload", i)
		}
	}
	headers := claudeHeaders["no_caller_ua"].(http.Header)
	if headers.Get("User-Agent") != buildinfo.UserAgent() {
		t.Fatalf("unexpected gateway identity %q, want %q", headers.Get("User-Agent"), buildinfo.UserAgent())
	}
	if claudeHeaders["caller_ua"].(http.Header).Get("User-Agent") != "synthetic-own-client/1.0" {
		t.Fatal("caller identity overwritten")
	}
	t.Logf("three loopback requests: %d ms (observation, not a production benchmark)", time.Since(start).Milliseconds())
}
