package auth

import (
	"context"
	"testing"

	"github.com/router-for-me/CLIProxyAPI/v8/sdk/cliproxy/executor"
	"github.com/router-for-me/CLIProxyAPI/v8/sdk/cliproxy/usage"
)

func TestRoutingDecisionTracksOnlyDispatches(t *testing.T) {
	a := &Auth{ID: "a", Attributes: map[string]string{"priority": "11", "weight": "2"}}
	b := &Auth{ID: "b"}
	trace := WithDispatchTrace(t.Context(), []string{"x", "y"}, 1)
	affinity := NewSessionAffinitySelector(&WeightedRoundRobinSelector{})
	defer affinity.Stop()
	var p pickTrace
	traceSelector(p.context(trace), affinity, false)
	_ = p.selected(trace, b) // Candidate skipped before executor entry.
	selected := p.selected(trace, a)
	a.Attributes["priority"] = "0"
	execCtx := dispatchContext(selected, a, "y")
	first := usage.RoutingDecisionFromContext(execCtx)
	if usage.RoutingDecisionFromContext(ensureDispatchTrace(execCtx)) != nil {
		t.Fatal("nested request inherited parent decision")
	}
	if first == nil || first.Priority != 11 || !first.SessionAffinity || first.Strategy != "weighted-round-robin" ||
		first.AccountSwitch || !first.ModelFallback || first.Reason != "model_fallback" {
		t.Fatalf("first decision: %+v", first)
	}
	repeated := usage.RoutingDecisionFromContext(dispatchContext(selected, a, "y"))
	if repeated == nil || *repeated != *first {
		t.Fatalf("same credential re-entry: %+v", repeated)
	}
	next := usage.RoutingDecisionFromContext(dispatchContext(p.selected(trace, b), b, "y"))
	if next == nil || !next.AccountSwitch || !next.ModelFallback || next.Reason != "account_switch" {
		t.Fatalf("switch within a fallback: %+v", next)
	}
	changed := usage.RoutingDecisionFromContext(dispatchContext(p.selected(trace, a), a, "z"))
	if changed == nil || changed.AccountSwitch || changed.ConfigTag == first.ConfigTag {
		t.Fatalf("different upstream model or edited priority: %+v", changed)
	}
}

type decisionCountExecutor struct {
	schedulerTestExecutor
	got *usage.RoutingDecision
}

func (e *decisionCountExecutor) CountTokens(ctx context.Context, _ *Auth, _ executor.Request, _ executor.Options) (executor.Response, error) {
	e.got = usage.RoutingDecisionFromContext(ctx)
	return executor.Response{}, nil
}

func TestRoutingDecisionPinnedAndDelegated(t *testing.T) {
	m := NewManager(nil, &WeightedRoundRobinSelector{}, nil)
	e := &decisionCountExecutor{schedulerTestExecutor: schedulerTestExecutor{provider: "gemini"}}
	m.RegisterExecutor(e)
	const id, model = "decision-count-auth", "decision-count-model"
	if _, err := m.Register(t.Context(), &Auth{ID: id, Provider: "gemini", Status: StatusActive}); err != nil {
		t.Fatal(err)
	}
	registerSchedulerModels(t, "gemini", model, id)
	m.RefreshSchedulerAll()
	for _, strategy := range []string{"weighted-round-robin", "plugin", "fill-first"} {
		if strategy != "weighted-round-robin" {
			s := &fakePluginScheduler{handled: true}
			s.resp.Handled = true
			if strategy == "plugin" {
				s.resp.AuthID = id
			} else {
				s.resp.DelegateBuiltin = strategy
			}
			m.SetPluginScheduler(s)
		}
		opts := executor.Options{Metadata: map[string]any{executor.PinnedAuthMetadataKey: id}}
		e.got = nil
		if _, err := m.ExecuteCount(t.Context(), []string{"gemini"}, executor.Request{Model: model}, opts); err != nil {
			t.Fatal(err)
		}
		if e.got == nil || e.got.Strategy != strategy || e.got.Reason != "pinned" || e.got.AccountSwitch || e.got.ModelFallback {
			t.Fatalf("expected pinned %s, got %+v", strategy, e.got)
		}
	}
}
