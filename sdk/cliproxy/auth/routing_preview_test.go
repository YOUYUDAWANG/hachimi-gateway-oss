package auth

import (
	"reflect"
	"slices"
	"testing"
	"time"

	"github.com/router-for-me/CLIProxyAPI/v8/internal/registry"
	cliproxyexecutor "github.com/router-for-me/CLIProxyAPI/v8/sdk/cliproxy/executor"
)

func registerPreviewAuth(t *testing.T, m *Manager, a *Auth, model string) {
	t.Helper()
	a.ID = t.Name() + "-" + a.ID
	a.Status = StatusActive
	reg := registry.GetGlobalRegistry()
	reg.RegisterClient(a.ID, a.Provider, []*registry.ModelInfo{{ID: model}})
	t.Cleanup(func() { reg.UnregisterClient(a.ID) })
	if _, err := m.Register(WithSkipPersist(t.Context()), a); err != nil {
		t.Fatal(err)
	}
	a.EnsureIndex()
}

func previewForTest(t *testing.T, m *Manager, req RoutingPreviewRequest) *RoutingPreview {
	t.Helper()
	result, err := m.PreviewRouting(req)
	if err != nil {
		t.Fatal(err)
	}
	return result
}

func TestRoutingPreviewMatchesNextMixedPickWithoutAdvancing(t *testing.T) {
	for _, tc := range []struct {
		name      string
		selector  Selector
		mixed, ws bool
		prefix    string
	}{
		{"single", &RoundRobinSelector{}, false, false, ""},
		{"mixed", &RoundRobinSelector{}, true, false, ""},
		{"fill", &FillFirstSelector{}, true, false, ""},
		{"weighted", &WeightedRoundRobinSelector{}, true, false, ""},
		{"ws", &RoundRobinSelector{}, false, true, ""},
		{"weighted-ws", &WeightedRoundRobinSelector{}, false, true, ""},
		{"legacy", &RoundRobinSelector{}, false, false, "alias"},
		{"weighted-legacy", &WeightedRoundRobinSelector{}, false, false, "alias"},
		{"affinity", &RoundRobinSelector{}, false, false, ""},
	} {
		t.Run(tc.name, func(t *testing.T) {
			if tc.name == "affinity" {
				affinity := NewSessionAffinitySelector(tc.selector)
				tc.selector = affinity
				t.Cleanup(affinity.Stop)
				affinity.cache.Set("preview-existing", "untouched")
				defer func() {
					if id, ok := affinity.cache.Get("preview-existing"); !ok || id != "untouched" || affinity.cache.Len() != 1 {
						t.Fatal("binding was changed")
					}
				}()
			}
			m := NewManager(nil, tc.selector, nil)
			model := "test-preview-" + tc.name
			if tc.prefix != "" {
				model = tc.prefix + "/" + model
			}
			providers := []string{"codex"}
			if tc.mixed {
				providers = append(providers, "xai")
			}
			for _, provider := range providers {
				m.RegisterExecutor(schedulerTestExecutor{provider: provider})
			}
			for _, a := range []*Auth{
				{ID: "a", Provider: providers[len(providers)-1], Attributes: map[string]string{AttributeWeight: "3", "websockets": "true"}},
				{ID: "b", Provider: "codex", Attributes: map[string]string{"websockets": "true"}},
				{ID: "c", Provider: "codex"},
			} {
				a.Prefix = tc.prefix
				registerPreviewAuth(t, m, a, model)
			}
			ctx := t.Context()
			if tc.ws {
				ctx = cliproxyexecutor.WithDownstreamWebsocket(ctx)
			}
			req := RoutingPreviewRequest{Model: model + "(high)", Websocket: tc.ws}
			for range 7 {
				first := previewForTest(t, m, req)
				again := previewForTest(t, m, req)
				if !reflect.DeepEqual(first, again) || len(first.Candidates) != 3 || !first.Candidates[0].Selected {
					t.Fatalf("unstable preview: %+v, %+v", first, again)
				}
				got, _, _, err := m.pickNextMixed(ctx, providers, req.Model, cliproxyexecutor.Options{}, nil)
				if err != nil || got == nil || got.EnsureIndex() != first.Candidates[0].AuthIndex {
					t.Fatalf("preview %+v disagrees with next live selection (%v)", first, err)
				}
			}
		})
	}
}

func TestRoutingPreviewOverridesPinCooldownAndIsolation(t *testing.T) {
	m := NewManager(nil, &FillFirstSelector{}, nil)
	m.RegisterExecutor(schedulerTestExecutor{provider: "codex"})
	const model = "test-preview-overrides"
	high := &Auth{ID: "a", Provider: "codex", Attributes: map[string]string{"priority": "5", AttributeWeight: "0"}}
	ws := &Auth{ID: "b", Provider: "codex", Attributes: map[string]string{"websockets": "true"}}
	peer := &Auth{ID: "c", Provider: "codex"}
	cooling := &Auth{ID: "d", Provider: "codex", ModelStates: map[string]*ModelState{
		model: {Unavailable: true, NextRetryAfter: time.Now().Add(time.Hour)},
	}}
	for _, a := range []*Auth{high, ws, peer, cooling} {
		registerPreviewAuth(t, m, a, model)
	}
	other := &Auth{ID: "other", Provider: "codex", Prefix: "team"}
	registerPreviewAuth(t, m, other, "team/"+model)
	before := make(map[string]*Auth)
	for _, a := range m.List() {
		before[a.ID] = a
	}
	epoch := registry.GetGlobalRegistry().RegistrationEpoch()
	req := RoutingPreviewRequest{Model: model}
	check := func(want *Auth, reasons map[*Auth]string) *RoutingPreview {
		t.Helper()
		result := previewForTest(t, m, req)
		if len(result.Candidates) != len(before) {
			t.Fatalf("missing candidates: %+v", result)
		}
		for _, row := range result.Candidates {
			if row.Selected != (want != nil && row.AuthIndex == want.Index) || (row.Selected && !row.Eligible) {
				t.Fatalf("unexpected selection: %+v", result)
			}
			for auth, reason := range reasons {
				if row.AuthIndex == auth.Index && (row.Reason != reason || row.Eligible || row.Share != 0) {
					t.Fatalf("expected %q: %+v", reason, row)
				}
			}
		}
		return result
	}
	check(high, map[*Auth]string{ws: "lower_priority", cooling: "cooldown", other: "model_mismatch"})
	req.Websocket = true
	check(ws, map[*Auth]string{high: "websocket_preferred"})
	req.Overrides = []RoutingPreviewOverride{{AuthIndex: ws.Index, Simulate: "cooldown"}}
	check(high, map[*Auth]string{ws: "cooldown", peer: "lower_priority"})
	req.Overrides = nil
	req.PinnedAuthIndex = peer.Index
	check(peer, map[*Auth]string{ws: "pinned_elsewhere"})
	req.PinnedAuthIndex = cooling.Index
	if result := check(nil, map[*Auth]string{cooling: "cooldown"}); result.Failure != "pinned_unavailable" {
		t.Fatal(result)
	}
	req = RoutingPreviewRequest{Model: model, Strategy: "weighted-round-robin", Overrides: []RoutingPreviewOverride{
		{AuthIndex: peer.Index, Weight: new(int64(3))},
	}}
	result := check(peer, map[*Auth]string{high: "zero_weight"})
	if result.Candidates[0].Share != 0.75 || result.Candidates[1].Share != 0.25 {
		t.Fatalf("wrong weighted shares: %+v", result)
	}
	req.Overrides = append(req.Overrides, RoutingPreviewOverride{AuthIndex: ws.Index, Priority: new(7)})
	check(ws, map[*Auth]string{peer: "lower_priority"})
	req.Overrides[1].Simulate = "excluded"
	req.Overrides[0].Simulate = "cooldown"
	check(nil, map[*Auth]string{ws: "excluded", peer: "cooldown"})
	req = RoutingPreviewRequest{Model: "team/" + model}
	check(other, map[*Auth]string{high: "model_mismatch"})
	for _, a := range m.List() {
		if !reflect.DeepEqual(before[a.ID], a) {
			t.Fatal("preview changed a registered credential or its cooldown")
		}
	}
	if epoch != registry.GetGlobalRegistry().RegistrationEpoch() {
		t.Fatal("preview changed the registry")
	}
}

func TestRoutingPreviewPendingCreditsAndPluginIsolation(t *testing.T) {
	const model = "test-preview-pending"
	weighted := &WeightedRoundRobinSelector{}
	m := NewManager(nil, weighted, nil)
	m.RegisterExecutor(schedulerTestExecutor{provider: "codex"})
	plugin := &fakePluginScheduler{}
	m.SetPluginScheduler(plugin)
	a, b := &Auth{ID: "a", Provider: "codex"}, &Auth{ID: "b", Provider: "codex"}
	registerPreviewAuth(t, m, a, model)
	registerPreviewAuth(t, m, b, model)
	_, pending := weighted.reserve("mixed:"+model, []*Auth{a, b}, a.ID)
	req := RoutingPreviewRequest{Model: model}
	result := previewForTest(t, m, req)
	if !result.Uncertain || !slices.Contains(result.Warnings, "plugin_not_evaluated") || plugin.calls != 0 || result.Candidates[0].AuthIndex != b.Index {
		t.Fatalf("plugin invoked or pending credit ignored: %+v", result)
	}
	pending.finish(false)
	if got := previewForTest(t, m, req).Candidates[0]; !got.Selected || got.AuthIndex != a.Index {
		t.Fatalf("preview consumed weighted credit: %+v", got)
	}
}

func TestRoutingPreviewPrivateIdentifiersAndMissingExecutor(t *testing.T) {
	m := NewManager(nil, nil, nil)
	const model = "test-preview-unregistered-executor"
	a := &Auth{ID: "a", Provider: "private@example.test", Index: "private-credential.json"}
	registerPreviewAuth(t, m, a, model)
	result := previewForTest(t, m, RoutingPreviewRequest{Model: model})
	row := result.Candidates[0]
	if row.Selected || row.Eligible || row.Reason != "executor_unavailable" || row.Provider != "custom" || row.AuthIndex == a.Index {
		t.Fatalf("unexpected preview: %+v", row)
	}
	if stored, ok := m.GetByID(a.ID); !ok || stored.Index != a.Index {
		t.Fatal("preview changed the stored index")
	}
}
