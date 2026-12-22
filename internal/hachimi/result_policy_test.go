package hachimi

import (
	"context"
	"net/http"
	"testing"
	"time"

	coreauth "github.com/router-for-me/CLIProxyAPI/v8/sdk/cliproxy/auth"
)

func setupManagerWithPolicy(t *testing.T, id, provider, model string) *coreauth.Manager {
	t.Helper()
	mgr := coreauth.NewManager(nil, nil, nil)
	mgr.SetResultPolicy(NewResultPolicy())
	record := &coreauth.Auth{
		ID:       id,
		Provider: provider,
		Status:   coreauth.StatusActive,
		ModelStates: map[string]*coreauth.ModelState{
			model: {Status: coreauth.StatusActive},
		},
	}
	if _, err := mgr.Register(context.Background(), record); err != nil {
		t.Fatalf("Register(%s) failed: %v", id, err)
	}
	return mgr
}

func TestResultPolicy_EdgeTunnelEOFAndCF524SkipCooldown(t *testing.T) {
	cases := []struct {
		name   string
		status int
		msg    string
	}{
		{
			name:   "trae2openai edge EOF wrapped as 502",
			status: http.StatusBadGateway,
			msg:    `[server_error] edge upstream error: Post "http://127.0.0.1:18097/v1/chat/completions": EOF`,
		},
		{
			name:   "edge connection reset wrapped as 502",
			status: http.StatusBadGateway,
			msg:    `edge upstream error: read tcp 127.0.0.1:18097: connection reset by peer`,
		},
		{
			name:   "cloudflare 524 origin timeout",
			status: 524,
			msg:    `upstream origin timeout (524)`,
		},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			mgr := setupManagerWithPolicy(t, "trae-1", "openai-compat", "trae-ent-claude")
			mgr.MarkResult(context.Background(), coreauth.Result{
				AuthID:          "trae-1",
				Provider:        "openai-compat",
				Model:           "trae-ent-claude",
				CredentialScope: true,
				Error: &coreauth.Error{
					HTTPStatus: tc.status,
					Message:    tc.msg,
				},
			})
			got, ok := mgr.GetByID("trae-1")
			if !ok || got == nil {
				t.Fatal("expected registered auth")
			}
			st := got.ModelStates["trae-ent-claude"]
			if st != nil && (st.Unavailable || !st.NextRetryAfter.IsZero()) {
				t.Fatalf("expected zero cooldown for %s, got unavailable=%v retryAfter=%v", tc.name, st.Unavailable, st.NextRetryAfter)
			}
		})
	}
}

func TestResultPolicy_403ClassificationAndDuration(t *testing.T) {
	t.Run("anthropic and xai prompt refusals cause zero cooldown", func(t *testing.T) {
		for _, body := range []string{
			`{"type":"error","error":{"type":"permission_error","message":"This request was blocked as it seems to violate Anthropic's Terms of Service restrictions."}}`,
			`{"code":"permission-denied","error":"I'm sorry, I can't help with that request."}`,
		} {
			mgr := setupManagerWithPolicy(t, "auth-refusal", "xai", "grok-4.7")
			mgr.MarkResult(context.Background(), coreauth.Result{
				AuthID:   "auth-refusal",
				Provider: "xai",
				Model:    "grok-4.7",
				Error:    &coreauth.Error{HTTPStatus: http.StatusForbidden, Message: body},
			})
			got, _ := mgr.GetByID("auth-refusal")
			st := got.ModelStates["grok-4.7"]
			if st != nil && (st.Unavailable || !st.NextRetryAfter.IsZero()) {
				t.Fatalf("prompt refusal must not cool model, got unavailable=%v retryAfter=%v", st.Unavailable, st.NextRetryAfter)
			}
		}
	})

	t.Run("ambiguous proxy 403 caps at 15s instead of 30m", func(t *testing.T) {
		mgr := setupManagerWithPolicy(t, "auth-proxy", "codex", "gpt-6.2-sol")
		before := time.Now()
		mgr.MarkResult(context.Background(), coreauth.Result{
			AuthID:          "auth-proxy",
			Provider:        "codex",
			Model:           "gpt-6.2-sol",
			CredentialScope: true,
			Error:           &coreauth.Error{HTTPStatus: http.StatusForbidden, Message: "Forbidden"},
		})
		got, _ := mgr.GetByID("auth-proxy")
		st := got.ModelStates["gpt-6.2-sol"]
		if st == nil || !st.Unavailable {
			t.Fatal("expected ambiguous 403 to trigger short failover cooldown")
		}
		remaining := st.NextRetryAfter.Sub(before)
		if remaining <= 0 || remaining > 20*time.Second {
			t.Fatalf("expected ~15s cooldown, got %v", remaining)
		}
	})

	t.Run("gcp billing 403 preserves 30m cooldown", func(t *testing.T) {
		mgr := setupManagerWithPolicy(t, "auth-billing", "vertex", "gcp-gemini-3.8-flash")
		before := time.Now()
		mgr.MarkResult(context.Background(), coreauth.Result{
			AuthID:   "auth-billing",
			Provider: "vertex",
			Model:    "gcp-gemini-3.8-flash",
			Error: &coreauth.Error{
				HTTPStatus: http.StatusForbidden,
				Message:    `{"error":{"status":"PERMISSION_DENIED","message":"This API method requires billing to be enabled."}}`,
			},
		})
		got, _ := mgr.GetByID("auth-billing")
		st := got.ModelStates["gcp-gemini-3.8-flash"]
		if st == nil || !st.Unavailable {
			t.Fatal("expected billing 403 to cool down")
		}
		if remaining := st.NextRetryAfter.Sub(before); remaining < 29*time.Minute {
			t.Fatalf("expected ~30m cooldown for billing 403, got %v", remaining)
		}
	})

	t.Run("tos_violation preserves terminal disabled state", func(t *testing.T) {
		mgr := setupManagerWithPolicy(t, "auth-tos", "antigravity", "gemini-3.8-pro")
		mgr.MarkResult(context.Background(), coreauth.Result{
			AuthID:   "auth-tos",
			Provider: "antigravity",
			Model:    "gemini-3.8-pro",
			Error:    &coreauth.Error{HTTPStatus: http.StatusForbidden, Code: "tos_violation", Message: "TOS violation"},
		})
		got, _ := mgr.GetByID("auth-tos")
		if got == nil || !got.Disabled || got.Status != coreauth.StatusDisabled {
			t.Fatalf("expected terminal disabled status for tos_violation, got %+v", got)
		}
	})
}

func TestResultPolicy_404And429Handling(t *testing.T) {
	t.Run("non-model 404 skips cooldown", func(t *testing.T) {
		mgr := setupManagerWithPolicy(t, "auth-404-res", "codex", "gpt-6.2-sol")
		mgr.MarkResult(context.Background(), coreauth.Result{
			AuthID:   "auth-404-res",
			Provider: "codex",
			Model:    "gpt-6.2-sol",
			Error:    &coreauth.Error{HTTPStatus: http.StatusNotFound, Message: `{"error":{"message":"Response resp_123 not found"}}`},
		})
		got, _ := mgr.GetByID("auth-404-res")
		st := got.ModelStates["gpt-6.2-sol"]
		if st != nil && (st.Unavailable || !st.NextRetryAfter.IsZero()) {
			t.Fatalf("expected zero cooldown for non-model 404, got unavailable=%v retryAfter=%v", st.Unavailable, st.NextRetryAfter)
		}
	})

	t.Run("model_not_found 404 caps at 2m instead of 12h", func(t *testing.T) {
		mgr := setupManagerWithPolicy(t, "auth-404-model", "vertex", "gcp-gemini-3.8-flash")
		before := time.Now()
		mgr.MarkResult(context.Background(), coreauth.Result{
			AuthID:   "auth-404-model",
			Provider: "vertex",
			Model:    "gcp-gemini-3.8-flash",
			Error:    &coreauth.Error{HTTPStatus: http.StatusNotFound, Message: "Publisher Model projects/x/locations/y/models/z was not found"},
		})
		got, _ := mgr.GetByID("auth-404-model")
		st := got.ModelStates["gcp-gemini-3.8-flash"]
		if st == nil || !st.Unavailable {
			t.Fatal("expected model_not_found 404 to cool down briefly")
		}
		remaining := st.NextRetryAfter.Sub(before)
		if remaining <= 0 || remaining > 2*time.Minute+5*time.Second {
			t.Fatalf("expected <=2m cooldown, got %v", remaining)
		}
	})

	t.Run("unhinted RPM 429 uses transient_rate_limit without backoff snowball", func(t *testing.T) {
		mgr := setupManagerWithPolicy(t, "auth-429-rpm", "vertex", "gcp-gemini-3.8-flash")
		for attempt := 0; attempt < 3; attempt++ {
			before := time.Now()
			mgr.MarkResult(context.Background(), coreauth.Result{
				AuthID:          "auth-429-rpm",
				Provider:        "vertex",
				Model:           "gcp-gemini-3.8-flash",
				CredentialScope: true,
				Error:           &coreauth.Error{HTTPStatus: http.StatusTooManyRequests, Message: "RESOURCE_EXHAUSTED: too many requests"},
			})
			got, _ := mgr.GetByID("auth-429-rpm")
			st := got.ModelStates["gcp-gemini-3.8-flash"]
			if st == nil || st.Quota.Exceeded || st.Quota.BackoffLevel != 0 {
				t.Fatalf("attempt %d: expected no quota exhaustion/backoff, got %+v", attempt, st)
			}
			remaining := st.NextRetryAfter.Sub(before)
			if remaining <= 0 || remaining > 20*time.Second {
				t.Fatalf("attempt %d: expected ~15s transient cooldown, got %v", attempt, remaining)
			}
		}
	})

	t.Run("unhinted daily quota 429 caps at 5m", func(t *testing.T) {
		mgr := setupManagerWithPolicy(t, "auth-429-daily", "openai-compat", "or-free")
		before := time.Now()
		mgr.MarkResult(context.Background(), coreauth.Result{
			AuthID:   "auth-429-daily",
			Provider: "openai-compat",
			Model:    "or-free",
			Error:    &coreauth.Error{HTTPStatus: http.StatusTooManyRequests, Message: "Rate limit exceeded: free-models-per-day"},
		})
		got, _ := mgr.GetByID("auth-429-daily")
		st := got.ModelStates["or-free"]
		remaining := st.NextRetryAfter.Sub(before)
		if remaining < 4*time.Minute || remaining > 5*time.Minute+5*time.Second {
			t.Fatalf("expected ~5m cooldown for unhinted daily limit, got %v", remaining)
		}
	})

	t.Run("explicit RetryAfter on 429 is respected verbatim", func(t *testing.T) {
		mgr := setupManagerWithPolicy(t, "auth-429-hint", "codex", "gpt-6.2-sol")
		hint := 90 * time.Second
		before := time.Now()
		mgr.MarkResult(context.Background(), coreauth.Result{
			AuthID:     "auth-429-hint",
			Provider:   "codex",
			Model:      "gpt-6.2-sol",
			RetryAfter: &hint,
			Error:      &coreauth.Error{HTTPStatus: http.StatusTooManyRequests, Message: "usage_limit_reached"},
		})
		got, _ := mgr.GetByID("auth-429-hint")
		st := got.ModelStates["gpt-6.2-sol"]
		remaining := st.NextRetryAfter.Sub(before)
		if remaining < 85*time.Second || remaining > 95*time.Second {
			t.Fatalf("expected explicit 90s RetryAfter preserved, got %v", remaining)
		}
	})
}
