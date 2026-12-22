package handlers

import (
	"context"
	"net/http"
	"os"
	"path/filepath"
	"sync"
	"testing"

	"github.com/router-for-me/CLIProxyAPI/v8/internal/registry"
	"github.com/router-for-me/CLIProxyAPI/v8/internal/slots"
	coreauth "github.com/router-for-me/CLIProxyAPI/v8/sdk/cliproxy/auth"
	coreexecutor "github.com/router-for-me/CLIProxyAPI/v8/sdk/cliproxy/executor"
	sdkconfig "github.com/router-for-me/CLIProxyAPI/v8/sdk/config"
)

// slotOverloadExecutor overloads "primary-model" and answers every other model.
type slotOverloadExecutor struct {
	failOnceStreamExecutor
	mu       sync.Mutex
	inStream bool
	failAll  bool
	seen     []string
}

func (e *slotOverloadExecutor) attempt(model string) error {
	e.mu.Lock()
	defer e.mu.Unlock()
	e.seen = append(e.seen, model)
	if e.failAll || model == "primary-model" {
		return &coreauth.Error{Code: "server_is_overloaded", Message: "Our servers are currently overloaded. Please try again later.", Retryable: true, HTTPStatus: http.StatusBadGateway}
	}
	return nil
}

func (e *slotOverloadExecutor) Execute(_ context.Context, _ *coreauth.Auth, req coreexecutor.Request, _ coreexecutor.Options) (coreexecutor.Response, error) {
	if err := e.attempt(req.Model); err != nil {
		return coreexecutor.Response{}, err
	}
	return coreexecutor.Response{Payload: []byte(`{"ok":true}`)}, nil
}

func (e *slotOverloadExecutor) ExecuteStream(_ context.Context, _ *coreauth.Auth, req coreexecutor.Request, _ coreexecutor.Options) (*coreexecutor.StreamResult, error) {
	err := e.attempt(req.Model)
	if err != nil && !e.inStream {
		return nil, err
	}
	ch := make(chan coreexecutor.StreamChunk, 1)
	if err != nil {
		ch <- coreexecutor.StreamChunk{Err: err}
	} else {
		ch <- coreexecutor.StreamChunk{Payload: []byte("ok")}
	}
	close(ch)
	return &coreexecutor.StreamResult{Headers: http.Header{}, Chunks: ch}, nil
}

func newSlotOverloadHandler(t *testing.T, executor *slotOverloadExecutor, failFast string) *BaseAPIHandler {
	t.Helper()
	path := filepath.Join(t.TempDir(), "slots.json")
	raw := `{"slots":{"slot/test":{"id":"slot/test","model":"primary-model","fallbacks":["backup-model"]` + failFast + `}}}`
	if err := os.WriteFile(path, []byte(raw), 0o600); err != nil {
		t.Fatal(err)
	}
	slots.SetFilePathForTest(path)
	t.Cleanup(func() { slots.SetFilePathForTest("") })

	manager := coreauth.NewManager(nil, nil, nil)
	manager.SetRetryConfig(3, 0, 0)
	manager.RegisterExecutor(executor)
	for _, id := range []string{"overload-a", "overload-b", "overload-c"} {
		auth := &coreauth.Auth{ID: id, Provider: "codex", Status: coreauth.StatusActive, Metadata: map[string]any{"email": id + "@example.com"}}
		if _, err := manager.Register(context.Background(), auth); err != nil {
			t.Fatal(err)
		}
		registry.GetGlobalRegistry().RegisterClient(id, "codex", []*registry.ModelInfo{{ID: "primary-model"}, {ID: "backup-model"}})
		t.Cleanup(func() { registry.GetGlobalRegistry().UnregisterClient(id) })
	}
	return NewBaseAPIHandlers(&sdkconfig.SDKConfig{}, manager)
}

func runSlotStream(h *BaseAPIHandler) (string, http.Header, int) {
	data, headers, errs := h.ExecuteStreamWithAuthManager(context.Background(), "openai", "slot/test", []byte(`{"model":"slot/test"}`), "")
	var got []byte
	if data != nil {
		for chunk := range data {
			got = append(got, chunk...)
		}
	}
	status := 0
	for msg := range errs {
		if msg != nil {
			status = msg.StatusCode
		}
	}
	return string(got), headers, status
}

const failFastOn = `,"fail_fast_on_overload":true`

func TestSlotOverloadFailFastGoesStraightToFallback(t *testing.T) {
	for name, inStream := range map[string]bool{"direct error": false, "error inside stream": true} {
		t.Run("stream/"+name, func(t *testing.T) {
			executor := &slotOverloadExecutor{inStream: inStream}
			got, headers, status := runSlotStream(newSlotOverloadHandler(t, executor, failFastOn))
			if got != "ok" || status != 0 || headers.Get(headerHGFallbackFrom) != "primary-model" {
				t.Fatalf("got %q status %d headers %v, want the fallback answer", got, status, headers)
			}
			if len(executor.seen) != 2 || executor.seen[1] != "backup-model" {
				t.Fatalf("attempts = %v, want one primary then the fallback", executor.seen)
			}
		})
	}
	t.Run("non-stream", func(t *testing.T) {
		executor := &slotOverloadExecutor{}
		_, _, errMsg := newSlotOverloadHandler(t, executor, failFastOn).ExecuteWithAuthManager(context.Background(), "openai", "slot/test", []byte(`{"model":"slot/test"}`), "")
		if errMsg != nil || len(executor.seen) != 2 || executor.seen[1] != "backup-model" {
			t.Fatalf("err %+v attempts %v, want one primary then the fallback", errMsg, executor.seen)
		}
	})
}

func TestSlotOverloadWithoutOptInKeepsCredentialRotation(t *testing.T) {
	executor := &slotOverloadExecutor{}
	runSlotStream(newSlotOverloadHandler(t, executor, ""))
	primary := 0
	for _, model := range executor.seen {
		if model == "primary-model" {
			primary++
		}
	}
	if primary < 3 {
		t.Fatalf("attempts = %v, want every credential tried as before", executor.seen)
	}
}

func TestSlotOverloadLastCandidateStillRetriesAndReportsError(t *testing.T) {
	executor := &slotOverloadExecutor{failAll: true, inStream: true}
	_, _, status := runSlotStream(newSlotOverloadHandler(t, executor, failFastOn))
	if status != http.StatusBadGateway {
		t.Fatalf("status = %d, want the upstream 502", status)
	}
	if len(executor.seen) < 4 {
		t.Fatalf("attempts = %v, want the last candidate to keep rotating credentials", executor.seen)
	}
}
