package cliproxy

import (
	"testing"

	sdkauth "github.com/router-for-me/CLIProxyAPI/v8/sdk/auth"
	"github.com/router-for-me/CLIProxyAPI/v8/sdk/config"
)

func TestAntigravityDiscoversNewGeminiWithoutStaticCatalog(t *testing.T) {
	const model = "gemini-4-flash"
	svc := &Service{cfg: &config.Config{}}
	auth := antigravityTestAuth("new-model", "http://127.0.0.1:1")
	hints := antigravityModelCapabilityHints{
		ModelIDs: map[string]struct{}{model: {}, "tab_flash_preview": {}, "not-in-static": {}},
		catalogModels: map[string]sdkauth.AntigravityCatalogModel{
			model: {DisplayName: "Gemini 4 Flash"},
		},
		WebSearchModelIDs: map[string]struct{}{model: {}},
	}
	models := svc.antigravityModelsForHints(auth, hints)
	if len(models) != 1 || models[0].ID != model || !models[0].SupportsWebSearch {
		t.Fatalf("new upstream Gemini model not registered: %+v", models)
	}
	if models[0].ContextLength != 0 || models[0].Thinking != nil {
		t.Fatal("discovery invented static capabilities")
	}
	svc.cfg.OAuthExcludedModels = map[string][]string{"antigravity": {"gemini-4-*"}}
	if models := svc.antigravityModelsForHints(auth, hints); len(models) != 0 {
		t.Fatalf("discovery bypassed exclusions: %+v", models)
	}
	if models := filterAntigravityModels(nil, antigravityModelCapabilityHints{ModelIDs: map[string]struct{}{}}); len(models) != 0 {
		t.Fatal("empty upstream catalog retained models")
	}
}
