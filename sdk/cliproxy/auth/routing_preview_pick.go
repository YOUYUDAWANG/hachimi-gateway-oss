package auth

import (
	"context"
	"slices"
	"strings"

	cliproxyexecutor "github.com/router-for-me/CLIProxyAPI/v8/sdk/cliproxy/executor"
)

// The pool has already passed the per-credential route, cooldown, pin, transport
// and priority checks. No reservation or cursor change on a live selector is safe,
// even if it would be rolled back afterwards.
func (m *Manager) previewPick(ctx context.Context, selector, live Selector, providers []string, model string, pool []*Auth, legacy, affinity bool) *Auth {
	if len(pool) == 1 {
		return pool[0]
	}
	modelKey := canonicalModelLookupKey(model)
	if weighted, ok := selector.(*WeightedRoundRobinSelector); ok {
		if source := UnwrapWeightedRoundRobinSelector(live); source != nil {
			weighted.copyPreviewCredits(source, "mixed:"+modelKey, pool)
		}
	}
	opts := cliproxyexecutor.Options{Metadata: map[string]any{cliproxyexecutor.SessionAffinityProviderMetadataKey: "mixed"}}
	if legacy {
		// A sessionless affinity fallback receives the route model; bare
		// prevalidated selectors receive an empty availability model.
		arg := selectionArgForSelector(selector, model)
		if affinity {
			arg = model
		}
		if rr, ok := live.(*RoundRobinSelector); ok {
			key := "mixed:" + canonicalModelLookupKey(arg)
			rr.mu.Lock()
			selector.(*RoundRobinSelector).lastPicked = map[string]string{key: rr.lastPicked[key]}
			rr.mu.Unlock()
		}
		ctx = selectorContextForAvailableAuths(ctx, selector, model)
		if !affinity && len(providers) == 1 {
			ctx = context.WithValue(ctx, weightedTransportProviderKey{}, providers[0])
		}
		picked, _ := selector.Pick(ctx, "mixed", arg, opts, pool)
		return picked
	}

	// Materialize only the competing tier, in one pass, instead of rebuilding
	// every model shard or promoting expired entries on the live scheduler.
	s := newAuthScheduler(selector)
	priority := authPriority(pool[0])
	groups := make(map[string][]*scheduledAuth)
	for _, a := range pool {
		key := canonicalSchedulingProvider(executorKeyFromAuth(a))
		meta := &scheduledAuthMeta{auth: a, providerKey: key, priority: priority, weight: authWeight(a), websocketEnabled: AuthWebsocketsEnabled(a)}
		groups[key] = append(groups[key], &scheduledAuth{auth: a, meta: meta})
		s.authProviders[a.ID] = key
	}
	for key, entries := range groups {
		s.ensureProviderLocked(key).modelShards[modelKey] = &modelScheduler{
			modelKey: modelKey, priorityOrder: []int{priority},
			readyByPriority: map[int]*readyBucket{priority: buildReadyBucket(entries)},
		}
	}
	if _, ok := live.(*RoundRobinSelector); ok && m.scheduler != nil {
		m.scheduler.mu.Lock()
		key := strings.Join(providers, ",") + ":" + modelKey
		s.mixedCursors[key] = m.scheduler.mixedCursors[key]
		for provider, target := range s.providers {
			source := m.scheduler.providers[provider]
			if source == nil || source.modelShards[modelKey] == nil {
				continue
			}
			if bucket := source.modelShards[modelKey].readyByPriority[priority]; bucket != nil {
				copyBucket := target.modelShards[modelKey].readyByPriority[priority]
				copyBucket.all.lastPicked = bucket.all.lastPicked
				copyBucket.ws.lastPicked = bucket.ws.lastPicked
			}
		}
		m.scheduler.mu.Unlock()
	}
	picked, _, _ := s.pickMixed(ctx, providers, model, opts, nil)
	return picked
}

// Clone only this route's exact or dynamic pools, including pending credits.
// The live mutex and mutable slices must never be shared with the simulation.
func (s *WeightedRoundRobinSelector) copyPreviewCredits(source *WeightedRoundRobinSelector, route string, pool []*Auth) {
	ids := make([]string, len(pool))
	for i, a := range pool {
		ids[i] = a.ID
	}
	key := weightedPoolDigest(route, ids)
	clone := func(state *weightedPoolState) *weightedPoolState {
		copied := *state
		copied.next = nil
		copied.members = slices.Clone(state.members)
		copied.lastActiveIDs = slices.Clone(state.lastActiveIDs)
		return &copied
	}
	source.mu.Lock()
	defer source.mu.Unlock()
	for state := source.states[key]; state != nil; state = state.next {
		if state.matches(route, ids) {
			s.states = map[[32]byte]*weightedPoolState{key: clone(state)}
			s.stateCount = 1
			break
		}
	}
	for _, transport := range []string{"", "http", "ws"} {
		dKey := dynamicWeightedPoolKey(route, authPriority(pool[0]), transport)
		if state := source.largeStates[dKey]; state != nil {
			if s.largeStates == nil {
				s.largeStates = make(map[string]*weightedPoolState)
			}
			s.largeStates[dKey] = clone(state)
			s.largeOrder = append(s.largeOrder, dKey)
		}
	}
}
