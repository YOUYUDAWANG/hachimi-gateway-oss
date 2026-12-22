package openai

import (
	"context"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"path/filepath"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/gin-gonic/gin"
	"github.com/router-for-me/CLIProxyAPI/v8/internal/logging"
	coreusage "github.com/router-for-me/CLIProxyAPI/v8/sdk/cliproxy/usage"
)

type fishUsageCapture struct {
	mu      sync.Mutex
	records []coreusage.Record
	metas   []logging.ClientRequestMetadata
}

func (p *fishUsageCapture) HandleUsage(ctx context.Context, record coreusage.Record) {
	p.mu.Lock()
	defer p.mu.Unlock()
	p.records = append(p.records, record)
	p.metas = append(p.metas, logging.GetClientRequestMetadata(ctx))
}

func (p *fishUsageCapture) waitFor(t *testing.T, n int) ([]coreusage.Record, []logging.ClientRequestMetadata) {
	t.Helper()
	deadline := time.Now().Add(3 * time.Second)
	for {
		records, metas := p.snapshot()
		if len(records) >= n || time.Now().After(deadline) {
			return records, metas
		}
		time.Sleep(20 * time.Millisecond)
	}
}

func (p *fishUsageCapture) snapshot() ([]coreusage.Record, []logging.ClientRequestMetadata) {
	p.mu.Lock()
	defer p.mu.Unlock()
	return append([]coreusage.Record(nil), p.records...), append([]logging.ClientRequestMetadata(nil), p.metas...)
}

func performFishSpeechWithTag(t *testing.T, handler gin.HandlerFunc, body, tag string) *httptest.ResponseRecorder {
	t.Helper()
	gin.SetMode(gin.TestMode)
	router := gin.New()
	router.POST("/v1/audio/speech", handler)
	req := httptest.NewRequest(http.MethodPost, "/v1/audio/speech", strings.NewReader(body))
	req.Header.Set("Content-Type", "application/json")
	req.Header.Set("User-Agent", "fish-test-client/1.0")
	if tag != "" {
		req.Header.Set(logging.InternalClientTagHeader, tag)
	}
	resp := httptest.NewRecorder()
	router.ServeHTTP(resp, req)
	return resp
}

func TestFishSpeechUsageRecordedWithClientTag(t *testing.T) {
	capture := &fishUsageCapture{}
	coreusage.RegisterNamedPlugin("fish-usage-test", capture)
	upstream := &fishUpstreamCapture{resp: []byte("ID3fishaudio"), ctype: "audio/mpeg"}
	newFishUpstream(t, upstream)
	setFishKeyFile(t, "FISH_AUDIO_API_KEY=test-fish-key\n")
	handler, _ := newSpeechRoutingTestHandlers(t, &speechCaptureExecutor{})

	secretText := "这是不应被记录的输入文本"
	before, _ := capture.snapshot()
	resp := performFishSpeechWithTag(t, handler.AudioSpeech, `{"model":"s3-pro-free","input":"`+secretText+`"}`, "fish-test")
	if resp.Code != http.StatusOK {
		t.Fatalf("status = %d: %s", resp.Code, resp.Body.String())
	}
	records, metas := capture.waitFor(t, len(before)+1)
	if len(records) != len(before)+1 {
		t.Fatalf("usage records = %d, want %d", len(records), len(before)+1)
	}
	rec := records[len(records)-1]
	meta := metas[len(metas)-1]
	if rec.Model != "s3-pro-free" || rec.Provider != "fish-audio" {
		t.Fatalf("record model/provider = %q/%q", rec.Model, rec.Provider)
	}
	if rec.Failed {
		t.Fatalf("record marked failed")
	}
	if !strings.Contains(meta.UserAgent, "hg-tag:fish-test") {
		t.Fatalf("client descriptor = %q, want hg-tag:fish-test", meta.UserAgent)
	}
	blob, _ := json.Marshal(rec)
	if strings.Contains(string(blob), secretText) || strings.Contains(meta.UserAgent, secretText) {
		t.Fatalf("input text leaked into usage record")
	}
}

func TestFishSpeechPaidModelUsageRecordedAsFailed(t *testing.T) {
	capture := &fishUsageCapture{}
	coreusage.RegisterNamedPlugin("fish-usage-paid-test", capture)
	upstream := &fishUpstreamCapture{}
	newFishUpstream(t, upstream)
	handler, _ := newSpeechRoutingTestHandlers(t, &speechCaptureExecutor{})

	before, _ := capture.snapshot()
	resp := performFishSpeechWithTag(t, handler.AudioSpeech, `{"model":"speech-1.6","input":"hello"}`, "fish-test")
	if resp.Code != http.StatusBadRequest {
		t.Fatalf("status = %d", resp.Code)
	}
	records, _ := capture.waitFor(t, len(before)+1)
	if len(records) != len(before)+1 {
		t.Fatalf("usage records = %d, want %d", len(records), len(before)+1)
	}
	rec := records[len(records)-1]
	if !rec.Failed || rec.Fail.StatusCode != http.StatusBadRequest {
		t.Fatalf("failed=%v status=%d", rec.Failed, rec.Fail.StatusCode)
	}
	if upstream.calls != 0 {
		t.Fatalf("paid model reached upstream")
	}
}

func TestFishModelsListedInOpenAIModels(t *testing.T) {
	setFishKeyFile(t, "FISH_AUDIO_API_KEY=test-fish-key\n")
	handler, _ := newSpeechRoutingTestHandlers(t, &speechCaptureExecutor{})
	gin.SetMode(gin.TestMode)
	router := gin.New()
	router.GET("/v1/models", handler.OpenAIModels)
	resp := httptest.NewRecorder()
	router.ServeHTTP(resp, httptest.NewRequest(http.MethodGet, "/v1/models", nil))
	if resp.Code != http.StatusOK {
		t.Fatalf("status = %d", resp.Code)
	}
	var body struct {
		Data []map[string]any `json:"data"`
	}
	if err := json.Unmarshal(resp.Body.Bytes(), &body); err != nil {
		t.Fatal(err)
	}
	found := map[string]string{}
	for _, m := range body.Data {
		id, _ := m["id"].(string)
		owner, _ := m["owned_by"].(string)
		found[id] = owner
	}
	for _, id := range []string{"s3-pro-free", "s2.1-pro-free"} {
		owner, ok := found[id]
		if !ok || owner != "fish-audio" {
			t.Fatalf("model %s listed=%v owned_by=%q", id, ok, owner)
		}
	}
}

func TestChatAndResponsesRejectFishFreeModels(t *testing.T) {
	for _, model := range []string{"s3-pro-free", "s2.1-pro-free", "fish/s3-pro-free"} {
		t.Run(model, func(t *testing.T) {
			executor := &speechCaptureExecutor{}
			chat, responses := newSpeechRoutingTestHandlers(t, executor)
			requests := []struct {
				name    string
				path    string
				body    string
				handler gin.HandlerFunc
			}{
				{name: "chat", path: "/v1/chat/completions", body: `{"model":"` + model + `","messages":[{"role":"user","content":"hi"}]}`, handler: chat.ChatCompletions},
				{name: "responses", path: "/v1/responses", body: `{"model":"` + model + `","input":"hi"}`, handler: responses.Responses},
			}
			for _, request := range requests {
				resp := performSpeechRoutingRequest(t, request.path, request.body, request.handler)
				if resp.Code != http.StatusBadRequest {
					t.Fatalf("%s status = %d, want 400: %s", request.name, resp.Code, resp.Body.String())
				}
				if !strings.Contains(resp.Body.String(), "/v1/audio/speech") {
					t.Fatalf("%s body = %s, want speech endpoint hint", request.name, resp.Body.String())
				}
			}
			if models, _ := executor.calls(); len(models) != 0 {
				t.Fatalf("executor received fish speech model on chat route: %v", models)
			}
		})
	}
}

func TestFishModelsHiddenWithoutKey(t *testing.T) {
	t.Setenv(fishSpeechKeyEnv, "")
	t.Setenv(fishSpeechKeyFileEnv, filepath.Join(t.TempDir(), "missing.env"))
	t.Setenv("HOME", t.TempDir())
	handler, _ := newSpeechRoutingTestHandlers(t, &speechCaptureExecutor{})
	gin.SetMode(gin.TestMode)
	router := gin.New()
	router.GET("/v1/models", handler.OpenAIModels)
	resp := httptest.NewRecorder()
	router.ServeHTTP(resp, httptest.NewRequest(http.MethodGet, "/v1/models", nil))
	if strings.Contains(resp.Body.String(), "fish-audio") {
		t.Fatalf("fish models listed without key: %s", resp.Body.String())
	}
}

func TestFishSpeechUsageRecordsKeyIndex(t *testing.T) {
	resetFishSpeechKeyCounter()
	capture := &fishUsageCapture{}
	coreusage.RegisterNamedPlugin("fish-usage-key-index", capture)
	upstream := &fishUpstreamCapture{
		statusSeq: []int{http.StatusTooManyRequests, http.StatusOK},
		respSeq:   [][]byte{[]byte(`{"message":"rate limited"}`), []byte("ID3fishaudio")},
		ctype:     "audio/mpeg",
	}
	newFishUpstream(t, upstream)
	setFishKeyFile(t, "FISH_AUDIO_API_KEY=key-a\nFISH_AUDIO_API_KEYS=key-a,key-b\n")
	handler, _ := newSpeechRoutingTestHandlers(t, &speechCaptureExecutor{})
	before, _ := capture.snapshot()
	resp := performFishSpeechWithTag(t, handler.AudioSpeech, `{"model":"s3-pro-free","input":"hi"}`, "fish-test")
	if resp.Code != http.StatusOK {
		t.Fatalf("status = %d: %s", resp.Code, resp.Body.String())
	}
	records, _ := capture.waitFor(t, len(before)+1)
	if len(records) != len(before)+1 {
		t.Fatalf("usage records = %d, want %d", len(records), len(before)+1)
	}
	rec := records[len(records)-1]
	if rec.AuthIndex != "1" {
		t.Fatalf("auth index = %q, want 1 (failover key)", rec.AuthIndex)
	}
	if rec.Failed {
		t.Fatalf("record marked failed")
	}
	blob, _ := json.Marshal(rec)
	if strings.Contains(string(blob), "key-a") || strings.Contains(string(blob), "key-b") {
		t.Fatalf("fish key leaked into usage record")
	}
}
