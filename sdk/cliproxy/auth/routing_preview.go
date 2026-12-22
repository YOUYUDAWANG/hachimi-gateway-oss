package auth

import (
	"context"
	"errors"
	"slices"
	"sort"
	"strconv"
	"strings"
	"time"

	"github.com/router-for-me/CLIProxyAPI/v8/internal/credentialweight"
	"github.com/router-for-me/CLIProxyAPI/v8/internal/registry"
	"github.com/router-for-me/CLIProxyAPI/v8/internal/util"
	cliproxyexecutor "github.com/router-for-me/CLIProxyAPI/v8/sdk/cliproxy/executor"
)

// RoutingPreviewRequest models one local selection, without a payload or session lookup.
type RoutingPreviewRequest struct {
	Model           string                   `json:"model"`
	Strategy        string                   `json:"strategy,omitempty"`
	Websocket       bool                     `json:"websocket,omitempty"`
	PinnedAuthIndex string                   `json:"pinned_auth_index,omitempty"`
	Overrides       []RoutingPreviewOverride `json:"overrides,omitempty"`
}

type RoutingPreviewOverride struct {
	AuthIndex string `json:"auth_index"`
	Priority  *int   `json:"priority,omitempty"`
	Weight    *int64 `json:"weight,omitempty"`
	Simulate  string `json:"simulate,omitempty"`
}

// RoutingPreviewCandidate deliberately contains no credential ID, label, path or upstream error.
// Eligible means competing in the final tier. Share is the steady-state fraction, not a probability.
type RoutingPreviewCandidate struct {
	AuthIndex string  `json:"auth_index"`
	Provider  string  `json:"provider"`
	Priority  int     `json:"priority"`
	Weight    int64   `json:"weight"`
	Eligible  bool    `json:"eligible"`
	Selected  bool    `json:"selected"`
	Reason    string  `json:"reason"`
	Share     float64 `json:"share"`
}

type RoutingPreview struct {
	Model      string                    `json:"model"`
	Strategy   string                    `json:"strategy"`
	Candidates []RoutingPreviewCandidate `json:"candidates"`
	Failure    string                    `json:"failure,omitempty"`
	Uncertain  bool                      `json:"uncertain"`
	Warnings   []string                  `json:"warnings,omitempty"`
}

func (p *RoutingPreview) warn(reason string) {
	p.Uncertain = true
	p.Warnings = append(p.Warnings, reason)
}

// PreviewRouting never dispatches, consults plugins, refreshes credentials or reads a session.
// Only private copies of the relevant rotation state may participate in a pick.
func (m *Manager) PreviewRouting(req RoutingPreviewRequest) (*RoutingPreview, error) {
	req.Model = strings.TrimSpace(req.Model)
	req.PinnedAuthIndex = strings.TrimSpace(req.PinnedAuthIndex)
	if req.Model == "" {
		return nil, errors.New("model is required")
	}
	if m == nil || m.HomeEnabled() {
		return nil, errors.New("local routing unavailable")
	}
	version, generation := m.currentVersion(), m.selectorGeneration.Load()
	result := &RoutingPreview{Model: req.Model, Strategy: req.Strategy, Candidates: []RoutingPreviewCandidate{}}
	live := m.Selector()
	affinity, hasAffinity := live.(*SessionAffinitySelector)
	if hasAffinity {
		live = affinity.fallback
		if req.PinnedAuthIndex == "" {
			result.warn("session_not_evaluated")
		}
	}
	if m.snapshotPluginSchedulerRef() != nil {
		result.warn("plugin_not_evaluated")
	}
	if selectorStrategy(live) == schedulerStrategyCustom {
		result.warn("custom_selector_not_evaluated")
		live = nil
	}
	if req.Strategy == "" {
		switch live.(type) {
		case *FillFirstSelector:
			result.Strategy = "fill-first"
		case *WeightedRoundRobinSelector:
			result.Strategy = "weighted-round-robin"
		default:
			result.Strategy = "round-robin"
		}
	}
	var selector Selector
	switch result.Strategy {
	case "fill-first":
		selector = &FillFirstSelector{}
	case "round-robin":
		selector = &RoundRobinSelector{}
	case "weighted-round-robin":
		selector = &WeightedRoundRobinSelector{}
	default:
		return nil, errors.New("invalid strategy")
	}
	if selectorStrategy(selector) != selectorStrategy(live) {
		live = nil
		if result.Strategy != "fill-first" {
			result.warn("fresh_rotation")
		}
	}
	auths := m.List()
	simulated, err := applyPreviewOverrides(auths, req)
	if err != nil {
		return nil, err
	}
	model, registered := previewModelProviders(req.Model)
	var providers []string
	for _, key := range registered {
		if _, ok := m.Executor(key); ok {
			providers = append(providers, key)
		}
	}
	ctx := context.Background()
	if req.Websocket {
		ctx = cliproxyexecutor.WithDownstreamWebsocket(ctx)
	}
	weighted := selectorExcludesZeroWeight(selector)
	legacy := hasAffinity
	now := time.Now()
	ready := make([]*Auth, 0, len(auths))
	rows := make(map[string]int, len(auths))
	eligibility := authSelectionEligibilityForRequest(ctx, cliproxyexecutor.Options{})
	for _, a := range auths {
		provider := canonicalSchedulingProvider(executorKeyFromAuth(a))
		row := RoutingPreviewCandidate{
			AuthIndex: a.Index, Provider: previewProvider(a),
			Priority: authPriority(a), Weight: authWeight(a),
		}
		rows[a.ID] = len(result.Candidates)
		switch {
		case isAuthDisabled(a):
			row.Reason = "disabled"
		case !containsProvider(registered, provider):
			row.Reason = "model_mismatch"
		case !containsProvider(providers, provider):
			row.Reason = "executor_unavailable"
		case !eligibility.allows(a, model):
			row.Reason = "protocol_mismatch"
		default:
			legacy = legacy || m.routeAwareSelectionRequired(a, model) || requestAwareCredSelectionRequired(ctx, a)
			row.Reason = m.previewBlockReason(ctx, a, model, now, simulated[a.Index], req.PinnedAuthIndex, weighted)
			if row.Reason == "" {
				ready = append(ready, a)
			}
		}
		result.Candidates = append(result.Candidates, row)
	}
	if len(ready) == 0 {
		if m.lazyAntigravityCatalogEnabled() && req.PinnedAuthIndex == "" && (len(registered) == 0 || containsProvider(registered, "antigravity")) {
			result.warn("catalog_not_refreshed")
		}
		switch {
		case len(registered) == 0:
			result.Failure = "model_not_found"
		case req.PinnedAuthIndex != "":
			result.Failure = "pinned_unavailable"
		default:
			result.Failure = "no_eligible_candidate"
		}
	} else {
		ws := req.Websocket && len(providers) == 1 && providerPrefersWebsocketTransport(providers[0]) &&
			(!legacy || weighted && !hasAffinity)
		pool := result.competingTier(ctx, ready, rows, ws, legacy)
		pick := m.previewPick(ctx, selector, live, providers, model, pool, legacy, hasAffinity)
		result.markPool(pool, rows, pick)
	}
	if version != m.currentVersion() || generation != m.selectorGeneration.Load() {
		result.warn("routing_changed")
	}
	sort.Slice(result.Candidates, func(i, j int) bool {
		a, b := result.Candidates[i], result.Candidates[j]
		if a.Selected != b.Selected {
			return a.Selected
		}
		if a.Eligible != b.Eligible {
			return a.Eligible
		}
		if a.Priority != b.Priority {
			return a.Priority > b.Priority
		}
		return a.AuthIndex < b.AuthIndex
	})
	return result, nil
}

// Fast-path Codex/XAI prefers WebSocket even across priorities. The
// route-aware mixed selector only narrows the bare weighted top tier.
func (p *RoutingPreview) competingTier(ctx context.Context, ready []*Auth, rows map[string]int, ws, legacy bool) []*Auth {
	for _, a := range ready {
		p.Candidates[rows[a.ID]].Reason = "lower_priority"
	}
	pool := ready
	if legacy {
		pool = highestPriorityAuths(pool)
	}
	if ws {
		preferred := preferCodexWebsocketAuths(ctx, "codex", pool)
		if len(preferred) < len(pool) {
			for _, a := range pool {
				if !AuthWebsocketsEnabled(a) {
					p.Candidates[rows[a.ID]].Reason = "websocket_preferred"
				}
			}
			pool = preferred
		}
	}
	if !legacy {
		pool = highestPriorityAuths(pool)
	}
	sort.Slice(pool, func(i, j int) bool { return pool[i].ID < pool[j].ID })
	return pool
}

func (p *RoutingPreview) markPool(pool []*Auth, rows map[string]int, pick *Auth) {
	if pick == nil {
		p.Failure = "selection_failed"
	}
	var total float64
	for _, a := range pool {
		total += float64(p.Candidates[rows[a.ID]].Weight)
	}
	for _, a := range pool {
		row := &p.Candidates[rows[a.ID]]
		row.Eligible, row.Selected, row.Reason = true, pick != nil && pick.ID == a.ID, "eligible"
		if row.Selected {
			row.Reason = "selected"
		}
		switch p.Strategy {
		case "fill-first":
			if row.Selected {
				row.Share = 1
			}
		case "weighted-round-robin":
			row.Share = float64(row.Weight) / total
		default:
			row.Share = 1 / float64(len(pool))
		}
	}
}

func (m *Manager) previewBlockReason(ctx context.Context, a *Auth, model string, now time.Time, simulated, pin string, weighted bool) string {
	switch {
	case !m.authSupportsRouteModel(registry.GetGlobalRegistry(), a, model):
		return "model_mismatch"
	case simulated != "":
		return simulated
	case pin != "" && a.Index != pin:
		return "pinned_elsewhere"
	case weighted && authWeight(a) <= 0:
		return "zero_weight"
	}
	blocked, reason, next := isAuthBlockedForModelForRequest(ctx, a, m.selectionModelForAuth(a, model), now)
	switch {
	case !blocked:
		return ""
	case reason == blockReasonDisabled:
		return "disabled"
	case reason == blockReasonCooldown || next.After(now):
		return "cooldown"
	default:
		return "unavailable"
	}
}

// Compatibility executor keys can embed arbitrary account labels. Expose
// the provider family, never a key derived from an account or endpoint.
func previewProvider(a *Auth) string {
	provider := strings.ToLower(strings.TrimSpace(a.Provider))
	if a.Attributes["compat_name"] != "" || strings.HasPrefix(provider, "openai-compatible-") {
		return "openai-compatibility"
	}
	if len(provider) > 64 || strings.ContainsAny(provider, "@/\\: \t\r\n") {
		return "custom"
	}
	return provider
}

func applyPreviewOverrides(auths []*Auth, req RoutingPreviewRequest) (map[string]string, error) {
	byIndex := make(map[string]*Auth, len(auths))
	for _, a := range auths {
		index := a.EnsureIndex()
		// Embedders may supply arbitrary text instead of a local opaque index.
		if _, err := strconv.ParseUint(index, 16, 64); len(index) != 16 || err != nil {
			index = stableAuthIndex("preview:" + index)
			a.Index = index
		}
		if _, exists := byIndex[index]; exists {
			byIndex[index] = nil
		} else {
			byIndex[index] = a
		}
	}
	if pinned, exists := byIndex[req.PinnedAuthIndex]; req.PinnedAuthIndex != "" && exists && pinned == nil {
		return nil, errors.New("ambiguous pinned_auth_index")
	}
	simulated := make(map[string]string, len(req.Overrides))
	for _, change := range req.Overrides {
		index := strings.TrimSpace(change.AuthIndex)
		a := byIndex[index]
		if index == "" || a == nil {
			return nil, errors.New("unknown or ambiguous override auth_index")
		}
		if _, duplicate := simulated[index]; duplicate {
			return nil, errors.New("duplicate override auth_index")
		}
		if change.Simulate != "" && change.Simulate != "cooldown" && change.Simulate != "excluded" {
			return nil, errors.New("invalid simulate")
		}
		simulated[index] = change.Simulate
		if a.Attributes == nil {
			a.Attributes = make(map[string]string)
		}
		if change.Priority != nil {
			a.Attributes["priority"] = strconv.Itoa(*change.Priority)
		}
		if change.Weight != nil {
			weight, err := credentialweight.Normalize(*change.Weight)
			if err != nil {
				return nil, err
			}
			a.Attributes[AttributeWeight] = strconv.FormatInt(weight, 10)
		}
	}
	return simulated, nil
}

// Match the API's exact Copilot route precedence and preserve thinking suffixes.
func previewModelProviders(model string) (string, []string) {
	base := canonicalModelKey(model)
	providers := util.GetProviderName(base)
	if base != model {
		exact := util.GetProviderName(model)
		if len(providers) == 0 || slices.Contains(exact, "copilot") {
			providers = exact
		}
	}
	if len(providers) == 0 && base == "auto" {
		if resolved, err := registry.GetGlobalRegistry().GetFirstAvailableModel(""); err == nil {
			model = resolved + strings.TrimPrefix(model, base)
			providers = util.GetProviderName(resolved)
		}
	}
	return model, normalizeProviderKeys(providers)
}
