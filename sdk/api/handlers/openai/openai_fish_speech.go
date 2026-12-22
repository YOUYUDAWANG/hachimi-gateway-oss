package openai

import (
	"bufio"
	"bytes"
	"context"
	"errors"
	"fmt"
	"io"
	"net/http"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"sync/atomic"
	"time"
	"unicode/utf8"

	"github.com/MoeForge/moego/json"
	"github.com/MoeForge/moego/ojson"
	"github.com/gin-gonic/gin"
	"github.com/router-for-me/CLIProxyAPI/v8/internal/runtime/executor/helps"
	"github.com/router-for-me/CLIProxyAPI/v8/sdk/api/handlers"
	log "github.com/sirupsen/logrus"
)

// Fish Audio free TTS bridge for Hachimi Gateway.
// Only the free Fish models are exposed; anything else that looks like a Fish
// model name is rejected locally and never forwarded upstream.

const (
	fishSpeechDefaultUpstream = "https://api.fish.audio/v1/tts"
	fishSpeechKeyEnv          = "FISH_AUDIO_API_KEY"
	fishSpeechKeysEnv         = "FISH_AUDIO_API_KEYS"
	fishSpeechKeyFileEnv      = "FISH_AUDIO_API_KEY_FILE"
	fishSpeechMaxResponse     = 64 << 20
	fishSpeechTimeout         = 120 * time.Second
	fishSpeechMaxRunes        = 60000
)

// fishSpeechFreeModels is the allowlist of Fish Audio models reachable via HG.
var fishSpeechFreeModels = map[string]struct{}{
	"s3-pro-free":   {},
	"s2.1-pro-free": {},
}

// fishSpeechUpstreamURL is overridable in tests.
var fishSpeechUpstreamURL = fishSpeechDefaultUpstream

var fishSpeechHTTPClient = &http.Client{Timeout: fishSpeechTimeout}

func fishSpeechModelName(model string) string {
	model = strings.ToLower(strings.TrimSpace(model))
	for _, prefix := range []string{"fish/", "fish-audio/", "fishaudio/"} {
		if strings.HasPrefix(model, prefix) {
			model = strings.TrimSpace(model[len(prefix):])
			break
		}
	}
	return model
}

func isFishSpeechFreeModel(model string) bool {
	_, ok := fishSpeechFreeModels[fishSpeechModelName(model)]
	return ok
}

// looksLikeFishSpeechModel matches Fish model families so paid Fish models get a
// clear "free models only" rejection instead of falling through to Grok TTS.
func looksLikeFishSpeechModel(model string) bool {
	m := fishSpeechModelName(model)
	if m == "" {
		return false
	}
	lower := strings.ToLower(strings.TrimSpace(model))
	if strings.HasPrefix(lower, "fish/") || strings.HasPrefix(lower, "fish-audio/") || strings.HasPrefix(lower, "fishaudio/") {
		return true
	}
	for _, prefix := range []string{"s1", "s2", "s3", "speech-1."} {
		if strings.HasPrefix(m, prefix) {
			return true
		}
	}
	return false
}

func fishSpeechKeyFileCandidates() []string {
	var out []string
	if p := strings.TrimSpace(os.Getenv(fishSpeechKeyFileEnv)); p != "" {
		out = append(out, p)
	}
	if home, err := os.UserHomeDir(); err == nil && home != "" {
		out = append(out, filepath.Join(home, ".secrets", "fish-audio.env"))
	}
	return out
}

func splitFishSpeechKeys(value string) []string {
	value = strings.TrimSpace(value)
	value = strings.Trim(value, `"'`)
	if value == "" {
		return nil
	}
	parts := strings.FieldsFunc(value, func(r rune) bool {
		return r == ',' || r == '\n' || r == '\r' || r == '\t' || r == ' '
	})
	out := make([]string, 0, len(parts))
	for _, part := range parts {
		part = strings.TrimSpace(part)
		part = strings.Trim(part, `"'`)
		if part != "" {
			out = append(out, part)
		}
	}
	return out
}

func appendUniqueFishSpeechKeys(dst []string, keys ...string) []string {
	seen := make(map[string]struct{}, len(dst)+len(keys))
	for _, key := range dst {
		seen[key] = struct{}{}
	}
	for _, key := range keys {
		key = strings.TrimSpace(key)
		if key == "" {
			continue
		}
		if _, exists := seen[key]; exists {
			continue
		}
		seen[key] = struct{}{}
		dst = append(dst, key)
	}
	return dst
}

func parseFishSpeechKeysFromFile(data []byte) []string {
	var singles, multiples []string
	scanner := bufio.NewScanner(bytes.NewReader(data))
	for scanner.Scan() {
		line := strings.TrimSpace(scanner.Text())
		if line == "" || strings.HasPrefix(line, "#") {
			continue
		}
		line = strings.TrimPrefix(line, "export ")
		key, value, ok := strings.Cut(line, "=")
		if !ok {
			continue
		}
		switch strings.TrimSpace(key) {
		case fishSpeechKeysEnv:
			multiples = appendUniqueFishSpeechKeys(multiples, splitFishSpeechKeys(value)...)
		case fishSpeechKeyEnv:
			singles = appendUniqueFishSpeechKeys(singles, splitFishSpeechKeys(value)...)
		}
	}
	return appendUniqueFishSpeechKeys(singles, multiples...)
}

// loadFishSpeechKeys returns configured Fish API keys without logging them.
// FISH_AUDIO_API_KEYS (comma or newline separated) is the multi-key list.
// FISH_AUDIO_API_KEY remains the backward-compatible single-key source and,
// when both are set, is prepended if it is not already in the list.
func loadFishSpeechKeys() []string {
	envKeys := splitFishSpeechKeys(os.Getenv(fishSpeechKeysEnv))
	envKey := strings.TrimSpace(os.Getenv(fishSpeechKeyEnv))
	if len(envKeys) > 0 || envKey != "" {
		var out []string
		if envKey != "" {
			out = appendUniqueFishSpeechKeys(out, envKey)
		}
		return appendUniqueFishSpeechKeys(out, envKeys...)
	}
	for _, path := range fishSpeechKeyFileCandidates() {
		data, err := os.ReadFile(path)
		if err != nil {
			continue
		}
		if keys := parseFishSpeechKeysFromFile(data); len(keys) > 0 {
			return keys
		}
	}
	return nil
}

// loadFishSpeechKey returns the first configured Fish API key.
func loadFishSpeechKey() string {
	keys := loadFishSpeechKeys()
	if len(keys) == 0 {
		return ""
	}
	return keys[0]
}

var fishSpeechKeyCounter atomic.Uint64

func resetFishSpeechKeyCounter() {
	fishSpeechKeyCounter.Store(0)
}

func nextFishSpeechKeyIndex(n int) int {
	if n <= 1 {
		return 0
	}
	return int((fishSpeechKeyCounter.Add(1) - 1) % uint64(n))
}

func fishSpeechRetryableStatus(status int) bool {
	switch status {
	case http.StatusUnauthorized, http.StatusPaymentRequired, http.StatusTooManyRequests:
		return true
	default:
		return status >= 500
	}
}

func doFishSpeechUpstream(ctx context.Context, payload []byte, model, key string) (int, []byte, string, error) {
	req, err := http.NewRequestWithContext(ctx, http.MethodPost, fishSpeechUpstreamURL, bytes.NewReader(payload))
	if err != nil {
		return 0, nil, "", err
	}
	req.Header.Set("Authorization", "Bearer "+key)
	req.Header.Set("Content-Type", "application/json")
	req.Header.Set("model", model)

	resp, err := fishSpeechHTTPClient.Do(req)
	if err != nil {
		return 0, nil, "", err
	}
	defer func() { _ = resp.Body.Close() }()
	data, err := io.ReadAll(io.LimitReader(resp.Body, fishSpeechMaxResponse))
	if err != nil {
		return resp.StatusCode, nil, "", err
	}
	return resp.StatusCode, data, resp.Header.Get("Content-Type"), nil
}

func fishSpeechFormat(raw []byte) (string, error) {
	format := strings.ToLower(strings.TrimSpace(ojson.GetBytesNoCopy(raw, "response_format").String()))
	switch format {
	case "", "mp3":
		return "mp3", nil
	case "wav", "opus":
		return format, nil
	default:
		return "", errors.New("response_format must be mp3, wav, or opus for Fish Audio models")
	}
}

func fishSpeechContentType(format string) string {
	switch format {
	case "wav":
		return "audio/wav"
	case "opus":
		return "audio/ogg"
	default:
		return "audio/mpeg"
	}
}

func buildFishSpeechPayload(raw []byte) ([]byte, string, error) {
	if !ojson.ValidBytes(raw) {
		return nil, "", errors.New("body must be valid JSON")
	}
	var fieldsBuf [4]ojson.Result
	fields := ojson.GetManyBytesNoCopy(fieldsBuf[:0], raw, "input", "text", "voice", "reference_id")
	text := strings.TrimSpace(fields[0].String())
	if text == "" {
		text = strings.TrimSpace(fields[1].String())
	}
	if text == "" {
		return nil, "", errors.New("input is required")
	}
	if utf8.RuneCountInString(text) > fishSpeechMaxRunes {
		return nil, "", errors.New("input is longer than 60000 characters")
	}
	format, err := fishSpeechFormat(raw)
	if err != nil {
		return nil, "", err
	}
	body := map[string]any{
		"text":   text,
		"format": format,
	}
	reference := strings.TrimSpace(fields[3].String())
	if reference == "" {
		voice := strings.TrimSpace(fields[2].String())
		if _, isOpenAIVoice := openAISpeechVoices[strings.ToLower(voice)]; voice != "" && !isOpenAIVoice {
			reference = voice
		}
	}
	if reference != "" {
		body["reference_id"] = reference
	}
	var optBuf [7]ojson.Result
	opts := ojson.GetManyBytesNoCopy(optBuf[:0], raw, "temperature", "top_p", "chunk_length", "condition_on_previous_chunks", "normalize", "language", "latency")
	if opts[0].Exists() && opts[0].Type == ojson.Number {
		v := opts[0].Float()
		if v >= 0 && v <= 1 {
			body["temperature"] = v
		}
	}
	if opts[1].Exists() && opts[1].Type == ojson.Number {
		v := opts[1].Float()
		if v > 0 && v <= 1 {
			body["top_p"] = v
		}
	}
	if opts[2].Exists() && opts[2].Type == ojson.Number {
		v := int(opts[2].Int())
		if v >= 100 && v <= 300 {
			body["chunk_length"] = v
		}
	}
	if opts[3].Exists() && (opts[3].Type == ojson.True || opts[3].Type == ojson.False) {
		body["condition_on_previous_chunks"] = opts[3].Bool()
	}
	if opts[4].Exists() && (opts[4].Type == ojson.True || opts[4].Type == ojson.False) {
		body["normalize"] = opts[4].Bool()
	}
	if opts[5].Exists() && opts[5].Type == ojson.String {
		if lang := normalizeFishSpeechLanguage(opts[5].String()); lang != "" {
			body["language"] = lang
		}
	}
	if opts[6].Exists() && opts[6].Type == ojson.String {
		switch strings.ToLower(strings.TrimSpace(opts[6].String())) {
		case "normal", "balanced", "low":
			body["latency"] = strings.ToLower(strings.TrimSpace(opts[6].String()))
		}
	}
	encoded, err := json.Marshal(body)
	if err != nil {
		return nil, "", err
	}
	return encoded, format, nil
}

func normalizeFishSpeechLanguage(raw string) string {
	lang := strings.TrimSpace(raw)
	if len(lang) < 2 || len(lang) > 16 || strings.EqualFold(lang, "auto") {
		return ""
	}
	for _, r := range lang {
		if !((r >= 'a' && r <= 'z') || (r >= 'A' && r <= 'Z') || r == '-' || r == '_') {
			return ""
		}
	}
	return strings.ReplaceAll(lang, "_", "-")
}

func (h *OpenAIAPIHandler) handleFishSpeech(c *gin.Context, raw []byte, model string) {
	model = fishSpeechModelName(model)
	usageCtx, reporter := h.newFishSpeechUsageReporter(c, model)
	payload, format, err := buildFishSpeechPayload(raw)
	if err != nil {
		reporter.PublishFailure(usageCtx, &fishSpeechError{status: http.StatusBadRequest, message: err.Error()})
		writeSpeechError(c, http.StatusBadRequest, err.Error())
		return
	}
	keys := loadFishSpeechKeys()
	if len(keys) == 0 {
		reporter.PublishFailure(usageCtx, &fishSpeechError{status: http.StatusServiceUnavailable, message: "Fish Audio API key is not configured on the gateway"})
		writeSpeechError(c, http.StatusServiceUnavailable, "Fish Audio API key is not configured on the gateway")
		return
	}

	ctx, cancel := context.WithTimeout(c.Request.Context(), fishSpeechTimeout)
	defer cancel()

	start := nextFishSpeechKeyIndex(len(keys))
	attempts := len(keys)
	if attempts > 5 {
		attempts = 5
	}
	used := start
	var (
		status      int
		data        []byte
		contentType string
		upErr       error
	)
	for i := 0; i < attempts; i++ {
		used = (start + i) % len(keys)
		if i == 0 {
			log.Infof("fish-audio using key index %d", used)
		} else {
			if upErr != nil {
				log.Warnf("fish-audio key index %d failed (upstream request error), failing over to key index %d", (used-1+len(keys))%len(keys), used)
			} else {
				log.Warnf("fish-audio key index %d returned HTTP %d, failing over to key index %d", (used-1+len(keys))%len(keys), status, used)
			}
		}
		status, data, contentType, upErr = doFishSpeechUpstream(ctx, payload, model, keys[used])
		if upErr == nil && status >= 200 && status < 300 {
			break
		}
		if i+1 >= attempts {
			break
		}
		if upErr != nil || fishSpeechRetryableStatus(status) {
			continue
		}
		break
	}

	indexLabel := strconv.Itoa(used)
	reporter.SetAuthIndex(indexLabel)
	c.Header("X-HG-TTS-Key-Index", indexLabel)

	if upErr != nil {
		reporter.PublishFailure(usageCtx, &fishSpeechError{status: http.StatusBadGateway, message: "Fish Audio upstream request failed"})
		writeSpeechError(c, http.StatusBadGateway, "Fish Audio upstream request failed")
		return
	}
	if status < 200 || status >= 300 {
		outStatus := status
		if outStatus == http.StatusUnauthorized || outStatus == http.StatusForbidden {
			outStatus = http.StatusBadGateway
		}
		msg := strings.TrimSpace(ojson.GetBytes(data, "message").String())
		if msg == "" {
			msg = http.StatusText(status)
		}
		// Record only the upstream status, never response bodies or input text.
		reporter.PublishFailure(usageCtx, &fishSpeechError{status: status, message: fmt.Sprintf("Fish Audio upstream HTTP %d", status)})
		c.JSON(outStatus, handlers.ErrorResponse{
			Error: handlers.ErrorDetail{
				Message: fmt.Sprintf("Fish Audio (%s) returned HTTP %d: %s", model, status, msg),
				Type:    "upstream_error",
			},
		})
		return
	}
	reporter.EnsurePublished(usageCtx)
	if speechContentTypeNeedsDefault(contentType) {
		contentType = fishSpeechContentType(format)
	}
	c.Header("Content-Type", contentType)
	c.Header("X-HG-TTS-Provider", "fish-audio")
	c.Header("X-HG-TTS-Model", model)
	c.Data(http.StatusOK, contentType, data)
}

const fishSpeechProvider = "fish-audio"

// fishSpeechListedModels are the free Fish models advertised on /v1/models.
// They are appended only to the model-list response and never registered in the
// model registry, so chat/completions routing cannot select them.
var fishSpeechListedModels = []string{"s3-pro-free", "s2.1-pro-free"}

func appendFishSpeechModels(models []map[string]any) []map[string]any {
	// Advertise the Fish models only when the gateway has a Fish key configured,
	// so isolated smoke configs without credentials keep an empty model list.
	if loadFishSpeechKey() == "" {
		return models
	}
	seen := make(map[string]struct{}, len(models))
	for _, m := range models {
		if id, ok := m["id"].(string); ok {
			seen[strings.ToLower(strings.TrimSpace(id))] = struct{}{}
		}
	}
	for _, id := range fishSpeechListedModels {
		if _, exists := seen[id]; exists {
			continue
		}
		models = append(models, map[string]any{
			"id":       id,
			"object":   "model",
			"created":  int64(0),
			"owned_by": fishSpeechProvider,
		})
	}
	return models
}

// newFishSpeechUsageReporter starts a usage record for a Fish speech request.
// The context comes from GetContextWithCancel so the client API key, endpoint
// and client descriptor (including /app/<tag>/ and key#tag client tags) are
// captured exactly as for other requests. No input text is recorded.
func (h *OpenAIAPIHandler) newFishSpeechUsageReporter(c *gin.Context, model string) (context.Context, *helps.UsageReporter) {
	usageCtx, _ := h.GetContextWithCancel(h, c, context.Background())
	return usageCtx, helps.NewUsageReporter(usageCtx, fishSpeechProvider, model, nil)
}

func writeFishSpeechNotFree(c *gin.Context, requested string) {
	writeSpeechError(c, http.StatusBadRequest, fmt.Sprintf("Model %s is not available: HG only exposes the free Fish Audio models s3-pro-free and s2.1-pro-free.", requested))
}

// fishSpeechError is a status-carrying error for usage failure records.
type fishSpeechError struct {
	status  int
	message string
}

func (e *fishSpeechError) Error() string { return e.message }

func (e *fishSpeechError) StatusCode() int { return e.status }
