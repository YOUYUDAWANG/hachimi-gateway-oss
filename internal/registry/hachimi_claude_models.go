package registry

// hachimiClaudeModels lists released Claude models that the shared upstream
// catalog does not carry yet. The remote catalog replaces the embedded one every
// refresh, so these are merged at publish time instead of edited into models.json.
// An upstream entry with the same ID always wins; drop an entry once it lands there.
func hachimiClaudeModels() []*ModelInfo {
	webSearch := true
	model := func(id, name, description string) *ModelInfo {
		return &ModelInfo{
			ID:                  id,
			Object:              "model",
			Created:             1797811200, // 2026-12-21
			OwnedBy:             "anthropic",
			Type:                "claude",
			DisplayName:         name,
			Description:         description,
			ContextLength:       1000000,
			MaxCompletionTokens: 128000,
			NativeCapabilities:  &NativeCapabilities{WebSearch: &webSearch},
			// Thinking is always on: both models reject "disabled" and "between_tools".
			Thinking: &ThinkingSupport{
				DynamicAllowed: true,
				Levels:         []string{"low", "medium", "high", "xhigh", "max"},
			},
			SupportedInputModalities:  []string{"text", "image"},
			SupportedOutputModalities: []string{"text"},
		}
	}
	return []*ModelInfo{
		model("claude-opus-5-6", "Claude Opus 5.6", "For long-running agentic coding and knowledge work"),
		model("claude-sonnet-5-6", "Claude Sonnet 5.6", "The best combination of speed and intelligence"),
	}
}

func appendMissingClaudeModels(models []*ModelInfo) []*ModelInfo {
	if len(models) == 0 {
		return models
	}
	known := make(map[string]struct{}, len(models))
	for _, model := range models {
		known[model.ID] = struct{}{}
	}
	for _, model := range hachimiClaudeModels() {
		if _, exists := known[model.ID]; !exists {
			models = append(models, model)
		}
	}
	return models
}
