package auth

import (
	"context"
	"crypto/sha256"
	"fmt"
	"strings"
	"sync"

	"github.com/router-for-me/CLIProxyAPI/v8/sdk/cliproxy/usage"
)

type dispatchTraceKey struct{}
type pickTraceKey struct{}
type selectedRouteKey struct{}

type dispatchTrace struct {
	slotTag       string
	modelFallback bool
	mu            sync.Mutex
	lastAuth      string
	lastModel     string
}

// WithDispatchTrace starts a new request-local trace for one route target,
// shared across retry rounds and stream bootstrap re-entry only.
func WithDispatchTrace(ctx context.Context, candidates []string, index int) context.Context {
	if ctx == nil {
		ctx = context.Background()
	}
	// A nested call must not inherit the caller's selection.
	if ctx.Value(selectedRouteKey{}) != nil {
		ctx = context.WithValue(ctx, selectedRouteKey{}, nil)
		ctx = usage.WithRoutingDecision(ctx, usage.RoutingDecision{})
	}
	trace := &dispatchTrace{modelFallback: index > 0}
	if len(candidates) != 0 {
		digest := sha256.Sum256([]byte(strings.Join(candidates, "\x00")))
		trace.slotTag = fmt.Sprintf("%x", digest[:8])
	}
	return context.WithValue(ctx, dispatchTraceKey{}, trace)
}

func ensureDispatchTrace(ctx context.Context) context.Context {
	if ctx != nil && ctx.Value(dispatchTraceKey{}) != nil && ctx.Value(selectedRouteKey{}) == nil {
		return ctx
	}
	return WithDispatchTrace(ctx, nil, 0)
}

// This scratch value is confined to a synchronous pick. Never look up the
// manager's current selector after selection: a hot reload can replace it.
type pickTrace struct {
	strategy string
	affinity bool
	pinned   bool
}

func (p *pickTrace) context(ctx context.Context) context.Context {
	if ctx == nil {
		ctx = context.Background()
	}
	return context.WithValue(ctx, pickTraceKey{}, p)
}

func recordPick(ctx context.Context, pick pickTrace) {
	if ctx == nil {
		return
	}
	if p, ok := ctx.Value(pickTraceKey{}).(*pickTrace); ok {
		*p = pick
	}
}

func traceStrategy(ctx context.Context, strategy schedulerStrategy, affinity, pinned bool) {
	p := pickTrace{strategy: "custom", affinity: affinity, pinned: pinned}
	switch strategy {
	case schedulerStrategyRoundRobin:
		p.strategy = "round-robin"
	case schedulerStrategyWeightedRoundRobin:
		p.strategy = "weighted-round-robin"
	case schedulerStrategyFillFirst:
		p.strategy = "fill-first"
	}
	recordPick(ctx, p)
}

func traceSelector(ctx context.Context, selector Selector, pinned bool) {
	affinity, wrapped := selector.(*SessionAffinitySelector)
	if wrapped && affinity != nil {
		selector = affinity.fallback
	}
	traceStrategy(ctx, selectorStrategy(selector), wrapped, pinned)
}

func (p pickTrace) selected(ctx context.Context, auth *Auth) context.Context {
	trace, _ := ctx.Value(dispatchTraceKey{}).(*dispatchTrace)
	if trace == nil || p.strategy == "" || auth == nil {
		return ctx
	}
	d := usage.RoutingDecision{
		Strategy: p.strategy, Priority: authPriority(auth), Weight: authWeight(auth),
		SessionAffinity: p.affinity, Reason: "selected", ModelFallback: trace.modelFallback,
	}
	if p.pinned {
		d.Reason = "pinned"
	}
	// Fingerprint only the observed routing knobs and slot order, never the
	// whole config (which includes secrets) or transient scheduler state.
	digest := sha256.Sum256([]byte(fmt.Sprintf("%s:%d:%d:%t:%s", d.Strategy, d.Priority, d.Weight, d.SessionAffinity, trace.slotTag)))
	d.ConfigTag = fmt.Sprintf("%x", digest[:8])
	return context.WithValue(ctx, selectedRouteKey{}, d)
}

// Compare actual executor entries, not the scheduler's exclusion set: a
// candidate can be skipped or fail preparation without being dispatched.
func dispatchContext(ctx context.Context, auth *Auth, model string) context.Context {
	d, ok := ctx.Value(selectedRouteKey{}).(usage.RoutingDecision)
	if !ok || auth == nil {
		return ctx
	}
	trace, _ := ctx.Value(dispatchTraceKey{}).(*dispatchTrace)
	if trace == nil {
		return ctx
	}
	trace.mu.Lock()
	d.AccountSwitch = trace.lastModel == model && trace.lastAuth != "" && auth.ID != "" && trace.lastAuth != auth.ID
	trace.lastModel, trace.lastAuth = model, auth.ID
	trace.mu.Unlock()
	switch {
	case d.AccountSwitch:
		d.Reason = "account_switch"
	case d.ModelFallback:
		d.Reason = "model_fallback"
	}
	return usage.WithRoutingDecision(ctx, d)
}
