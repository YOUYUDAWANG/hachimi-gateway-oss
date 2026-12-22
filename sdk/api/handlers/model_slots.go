package handlers

import (
	"net/http"
	"strings"

	"github.com/MoeForge/moego/ojson"
	"github.com/gin-gonic/gin"
	"github.com/router-for-me/CLIProxyAPI/v8/internal/interfaces"
	"github.com/router-for-me/CLIProxyAPI/v8/internal/slots"
	coreauth "github.com/router-for-me/CLIProxyAPI/v8/sdk/cliproxy/auth"
	"golang.org/x/net/context"
)

// SlotRequestedModelGinKey stores the original business slot ID when an endpoint
// (such as /v1/images/generations) resolves the slot before entering BaseAPIHandler.
const SlotRequestedModelGinKey = "hg_slot_requested_model"

const (
	headerHGSlot          = "X-HG-Slot"
	headerHGResolvedModel = "X-HG-Resolved-Model"
	headerHGFallbackFrom  = "X-HG-Fallback-From"
)

func slotRequestedModelFromContext(ctx context.Context, fallback string) string {
	if ctx != nil {
		if ginCtx, ok := ctx.Value("gin").(*gin.Context); ok && ginCtx != nil {
			if raw, exists := ginCtx.Get(SlotRequestedModelGinKey); exists {
				if s, ok := raw.(string); ok && strings.TrimSpace(s) != "" {
					return strings.TrimSpace(s)
				}
			}
		}
	}
	return fallback
}

// ResolveSlotModel resolves a requested model name against configured business slots.
func ResolveSlotModel(modelName string) (slotID string, candidates []string, matched bool) {
	return slots.ResolveCandidates(modelName)
}

// slotTargetContext prepares the context for one slot candidate. Only a candidate
// that still has a successor may fail fast; the last one keeps normal retries.
func slotTargetContext(ctx context.Context, slotID string, candidates []string, index int) context.Context {
	ctx = coreauth.WithDispatchTrace(ctx, candidates, index)
	if index+1 < len(candidates) {
		if slot, ok := slots.Lookup(slotID); ok && slot.FailFastOnOverload {
			ctx = coreauth.WithOverloadFailFast(ctx)
		}
	}
	return ctx
}

// ResolveSlotPrimary resolves a requested model name to its primary target model.
func ResolveSlotPrimary(modelName string) (slotID string, primary string, matched bool) {
	return slots.ResolvePrimary(modelName)
}

func rewritePayloadModel(rawJSON []byte, targetModel string) []byte {
	if len(rawJSON) == 0 || strings.TrimSpace(targetModel) == "" {
		return rawJSON
	}
	if !ojson.GetBytesNoCopy(rawJSON, "model").Exists() {
		return rawJSON
	}
	doc := ojson.NewDoc(rawJSON)
	if err := doc.Set("model", targetModel); err != nil {
		return rawJSON
	}
	return doc.Bytes()
}

func shouldFallbackSlotError(errMsg *interfaces.ErrorMessage) bool {
	if errMsg == nil {
		return false
	}
	switch errMsg.StatusCode {
	case http.StatusForbidden,
		http.StatusNotFound,
		http.StatusRequestTimeout,
		http.StatusTooManyRequests,
		http.StatusInternalServerError,
		http.StatusBadGateway,
		http.StatusServiceUnavailable,
		http.StatusGatewayTimeout,
		529:
		return true
	case http.StatusBadRequest:
		if errMsg.Error == nil {
			return false
		}
		low := strings.ToLower(errMsg.Error.Error())
		return strings.Contains(low, "model_not_found") ||
			strings.Contains(low, "unknown provider") ||
			strings.Contains(low, "no auth") ||
			strings.Contains(low, "cooldown") ||
			strings.Contains(low, "quota") ||
			strings.Contains(low, "unsupported model")
	default:
		return errMsg.StatusCode >= 500
	}
}

func decorateSlotResponseHeaders(headers http.Header, slotID, resolvedModel, primaryModel string) http.Header {
	if strings.TrimSpace(slotID) == "" {
		return headers
	}
	if headers == nil {
		headers = make(http.Header)
	}
	headers.Set(headerHGSlot, slotID)
	if strings.TrimSpace(resolvedModel) != "" {
		headers.Set(headerHGResolvedModel, resolvedModel)
	}
	if strings.TrimSpace(primaryModel) != "" && strings.TrimSpace(resolvedModel) != "" && resolvedModel != primaryModel {
		headers.Set(headerHGFallbackFrom, primaryModel)
	}
	return headers
}

// AppendSlotModels appends enabled business model slots to a /v1/models list so clients
// that validate model IDs against /v1/models can discover and select them.
func AppendSlotModels(models []map[string]any) []map[string]any {
	enabled := slots.ListEnabled()
	if len(enabled) == 0 {
		return models
	}
	seen := make(map[string]struct{}, len(models))
	for _, m := range models {
		if id, ok := m["id"].(string); ok {
			seen[strings.ToLower(strings.TrimSpace(id))] = struct{}{}
		}
	}
	out := make([]map[string]any, len(models), len(models)+len(enabled))
	copy(out, models)
	for _, s := range enabled {
		low := strings.ToLower(strings.TrimSpace(s.ID))
		if _, exists := seen[low]; exists {
			continue
		}
		seen[low] = struct{}{}
		created := s.UpdatedAt
		if created > 1e12 {
			created = created / 1000
		}
		out = append(out, map[string]any{
			"id":       s.ID,
			"object":   "model",
			"created":  created,
			"owned_by": "hachimi-slot",
		})
	}
	return out
}
