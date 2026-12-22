package handlers

import (
	"context"
	"os"
	"path/filepath"
	"testing"

	"github.com/router-for-me/CLIProxyAPI/v8/internal/registry"
	"github.com/router-for-me/CLIProxyAPI/v8/internal/slots"
	coreauth "github.com/router-for-me/CLIProxyAPI/v8/sdk/cliproxy/auth"
	coreexecutor "github.com/router-for-me/CLIProxyAPI/v8/sdk/cliproxy/executor"
	"github.com/router-for-me/CLIProxyAPI/v8/sdk/cliproxy/usage"
	sdkconfig "github.com/router-for-me/CLIProxyAPI/v8/sdk/config"
)

func TestRoutingDecisionDispatch(t *testing.T) {
	path := filepath.Join(t.TempDir(), "slots.json")
	const config = `{"version":1,"slots":{"slot/decision":{"id":"slot/decision","model":"decision-primary","fallbacks":["decision-backup"],"enabled":true}}}`
	if err := os.WriteFile(path, []byte(config), 0600); err != nil {
		t.Fatal(err)
	}
	slots.SetFilePathForTest(path)
	t.Cleanup(func() { slots.SetFilePathForTest("") })
	for _, stream := range []bool{false, true} {
		t.Run(map[bool]string{true: "stream", false: "sync"}[stream], func(t *testing.T) {
			m := coreauth.NewManager(nil, &coreauth.FillFirstSelector{}, nil)
			var calls []context.Context
			run := func(ctx context.Context, req coreexecutor.Request) error {
				calls = append(calls, ctx)
				if req.Model != "decision-backup" {
					return modelExecutionStatusHeaderError{statusCode: 503, message: "upstream unavailable"}
				}
				return nil
			}
			executor := &modelExecutionCaptureExecutor{provider: "gemini"}
			executor.execute = func(ctx context.Context, _ *coreauth.Auth, req coreexecutor.Request, _ coreexecutor.Options) (coreexecutor.Response, error) {
				return coreexecutor.Response{Payload: []byte(`{}`)}, run(ctx, req)
			}
			executor.stream = func(ctx context.Context, _ *coreauth.Auth, req coreexecutor.Request, _ coreexecutor.Options) (*coreexecutor.StreamResult, error) {
				if err := run(ctx, req); err != nil {
					return nil, err
				}
				ch := make(chan coreexecutor.StreamChunk, 1)
				ch <- coreexecutor.StreamChunk{Payload: []byte(`data: {}` + "\n\n")}
				close(ch)
				return &coreexecutor.StreamResult{Chunks: ch}, nil
			}
			m.RegisterExecutor(executor)
			for i, priority := range []string{"10", "5", "0"} {
				model := "decision-primary"
				if i == 2 {
					model = "decision-backup"
				}
				id := "decision-auth-" + priority
				a := &coreauth.Auth{ID: id, Provider: "gemini", Status: coreauth.StatusActive,
					Attributes: map[string]string{"priority": priority, "weight": "3"}}
				if _, err := m.Register(t.Context(), a); err != nil {
					t.Fatal(err)
				}
				registry.GetGlobalRegistry().RegisterClient(id, a.Provider, []*registry.ModelInfo{{ID: model}})
				t.Cleanup(func() { registry.GetGlobalRegistry().UnregisterClient(id) })
			}
			m.RefreshSchedulerAll()
			h := NewBaseAPIHandlers(&sdkconfig.SDKConfig{}, m)
			payload := []byte(`{"model":"slot/decision"}`)
			if stream {
				chunks, _, errs := h.ExecuteStreamWithAuthManager(t.Context(), "openai", "slot/decision", payload, "")
				if chunks != nil {
					for range chunks {
					}
				}
				if errs != nil {
					if err := <-errs; err != nil {
						t.Fatal(err)
					}
				}
			} else if _, _, err := h.ExecuteWithAuthManager(t.Context(), "openai", "slot/decision", payload, ""); err != nil {
				t.Fatal(err)
			}
			if len(calls) != 3 {
				t.Fatalf("got %d dispatches, want 3", len(calls))
			}
			// Simulate late publication, after both a retry and a slot fallback.
			m.SetSelector(&coreauth.RoundRobinSelector{})
			for i, ctx := range calls {
				d := usage.RoutingDecisionFromContext(ctx)
				if d == nil || d.Strategy != "fill-first" || d.Priority != 10-i*5 || d.Weight != 3 || len(d.ConfigTag) != 16 ||
					d.AccountSwitch != (i == 1) || d.ModelFallback != (i == 2) ||
					d.Reason != []string{"selected", "account_switch", "model_fallback"}[i] {
					t.Fatalf("dispatch %d decision: %+v", i, d)
				}
			}
		})
	}
}
