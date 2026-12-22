package registry

import "testing"

func claudeModelsByID(models []*ModelInfo) map[string][]*ModelInfo {
	out := map[string][]*ModelInfo{}
	for _, m := range models {
		out[m.ID] = append(out[m.ID], m)
	}
	return out
}

func TestHachimiClaudeModelsSurviveCatalogRefresh(t *testing.T) {
	t.Cleanup(func() { _, _ = publishCatalogBytes(embeddedModelsJSON) })
	// A remote refresh that lacks the 5.6 models must not remove them.
	if _, err := publishCatalogBytes([]byte(`{"claude":[{"id":"claude-opus-5-5"}]}`)); err != nil {
		t.Fatal(err)
	}
	got := claudeModelsByID(getModels().Claude)
	for _, id := range []string{"claude-opus-5-6", "claude-sonnet-5-6"} {
		if len(got[id]) != 1 {
			t.Fatalf("%s entries = %d, want 1", id, len(got[id]))
		}
		if th := got[id][0].Thinking; th == nil || th.ZeroAllowed || th.DisableType != "" {
			t.Fatalf("%s must not allow thinking to be turned off: %+v", id, th)
		}
	}
}

func TestHachimiClaudeModelsYieldToUpstreamEntry(t *testing.T) {
	t.Cleanup(func() { _, _ = publishCatalogBytes(embeddedModelsJSON) })
	if _, err := publishCatalogBytes([]byte(`{"claude":[{"id":"claude-opus-5-6","display_name":"upstream"}]}`)); err != nil {
		t.Fatal(err)
	}
	got := claudeModelsByID(getModels().Claude)["claude-opus-5-6"]
	if len(got) != 1 || got[0].DisplayName != "upstream" {
		t.Fatalf("upstream entry should win, got %+v", got)
	}
}
