package usage

import "context"

// RoutingDecision is an immutable, per-dispatch snapshot. It contains no
// credential identifiers, request text, candidate names or error messages.
type RoutingDecision struct {
	Strategy        string `json:"strategy"`
	Priority        int    `json:"priority"`
	Weight          int64  `json:"weight"`
	SessionAffinity bool   `json:"session_affinity"`
	Reason          string `json:"reason"`
	ConfigTag       string `json:"config_tag"`
	AccountSwitch   bool   `json:"account_switch"`
	ModelFallback   bool   `json:"model_fallback"`
}

type routingDecisionKey struct{}

func WithRoutingDecision(ctx context.Context, decision RoutingDecision) context.Context {
	if ctx == nil {
		ctx = context.Background()
	}
	return context.WithValue(ctx, routingDecisionKey{}, decision)
}

func RoutingDecisionFromContext(ctx context.Context) *RoutingDecision {
	if ctx != nil {
		if d, ok := ctx.Value(routingDecisionKey{}).(RoutingDecision); ok && d.Strategy != "" {
			return &d
		}
	}
	return nil
}
