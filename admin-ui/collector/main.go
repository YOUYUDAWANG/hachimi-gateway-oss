// HGE's read-only usage subscriber. Vendored MIT parser preserves legacy accounting.
package main

import (
	"encoding/json"
	"fmt"
	"hge-collector/resp"
	"hge-collector/usage"
	"os"
	"regexp"
	"strconv"
	"strings"
	"time"
	"unicode"
	"unicode/utf8"
)

const maxFailSummaryLimit = 500

var (
	leadingBracketTagRegex = regexp.MustCompile(`^\[([A-Za-z0-9_.:/\-]{1,80})\]\s*(.*)$`)
	summaryEmailRegex      = regexp.MustCompile(`(?i)\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\b`)
	summaryURLAuthRegex    = regexp.MustCompile(`(?i)([a-z][a-z0-9+.\-]*://)[^\s/@"']+@`)
	summaryQuerySecretRe   = regexp.MustCompile(`(?i)([?&](?:api[_-]?key|key|token|access[_-]?token|refresh[_-]?token|client[_-]?secret|secret|password|auth|sig|signature)=)[^&\s"']+`)
	summaryBearerRegex     = regexp.MustCompile(`(?i)\b(bearer|basic)\s+[A-Za-z0-9._~+/=*\-]+`)
	summaryTokenPrefixRe   = regexp.MustCompile(`\b(?:sk-[A-Za-z0-9_*\-]{6,}|AIza[A-Za-z0-9_*\-]{8,}|xai-[A-Za-z0-9_*\-]{6,}|eyJ[A-Za-z0-9_\-]{6,}(?:\.[A-Za-z0-9_\-]{2,})+|eyJ[A-Za-z0-9_.\-]{12,}|hg-[A-Za-z0-9_*\-]{10,}|gh[pousr]_[A-Za-z0-9_]{12,}|github_pat_[A-Za-z0-9_]{12,}|hf_[A-Za-z0-9]{12,}|xox[baprs]-[A-Za-z0-9\-]{10,}|AKIA[0-9A-Z]{16})`)
)

func main() {
	key, err := os.ReadFile(os.Getenv("HG_MANAGEMENT_KEY_FILE"))
	if err != nil {
		os.Exit(1)
	}
	enc := json.NewEncoder(os.Stdout)
	for {
		client, err := resp.Dial("http://127.0.0.1:8317", false)
		if err != nil {
			fmt.Fprintln(os.Stderr, "connect failed")
			time.Sleep(time.Second)
			continue
		}
		if err = client.Auth(strings.TrimSpace(string(key))); err == nil {
			err = client.Subscribe("usage")
		}
		if err != nil {
			client.Close()
			fmt.Fprintln(os.Stderr, "subscribe failed")
			time.Sleep(time.Second)
			continue
		}
		enc.Encode(map[string]any{"control": "connected", "at": time.Now().UnixMilli()})
		// Once subscribed, new records are broadcast. Drain only any earlier queued gap.
		if os.Getenv("HGE_DRAIN_BACKLOG") == "1" {
			backlog, e := resp.Dial("http://127.0.0.1:8317", false)
			if e == nil {
				e = backlog.Auth(strings.TrimSpace(string(key)))
			}
			if e == nil {
				for {
					items, e := backlog.Pop("usage", "right", 100)
					if e != nil {
						enc.Encode(map[string]any{"control": "backlog_error"})
						break
					}
					for _, raw := range items {
						emit(enc, raw)
					}
					if len(items) < 100 {
						break
					}
				}
			}
			if backlog != nil {
				backlog.Close()
			}
		}
		stop := make(chan struct{})
		go func() {
			ticker := time.NewTicker(10 * time.Second)
			defer ticker.Stop()
			for {
				select {
				case <-stop:
					return
				case <-ticker.C:
					client.SendSubscribePing()
				}
			}
		}()
		for {
			client.SetReadDeadline(time.Now().Add(35 * time.Second))
			_, raw, e := client.ReadMessage()
			if e != nil {
				break
			}
			if raw == "" {
				enc.Encode(map[string]any{"control": "heartbeat", "at": time.Now().UnixMilli()})
				continue
			}
			emit(enc, raw)
		}
		close(stop)
		client.Close()
		enc.Encode(map[string]any{"control": "disconnected", "at": time.Now().UnixMilli()})
		time.Sleep(time.Second)
	}
}

func emit(enc *json.Encoder, raw string) {
	var payload map[string]any
	if json.Unmarshal([]byte(raw), &payload) == nil && len(payload) == 1 && (payload["refresh"] == true || payload["support_refresh"] == true) {
		return
	}
	event, e := usage.NormalizeRaw([]byte(raw))
	if e != nil {
		enc.Encode(map[string]any{"control": "parse_error"})
		return
	}
	// Never forward raw request/response payloads, error bodies, or client IPs;
	// keep only a sanitized fail summary and a credential-redacted client user_agent/tag
	// so callers can be attributed without per-app keys.
	event.FailSummary = buildFailSummary(raw, event)
	clientUA := sanitizeClientDescriptor(event.UserAgent)
	event.RawJSON = ""
	event.FailBody = ""
	event.ClientIP = ""
	event.UserAgent = ""
	event.XForwardedFor = ""
	data, _ := json.Marshal(event)
	var record map[string]any
	json.Unmarshal(data, &record)
	if clientUA != "" {
		record["user_agent"] = clientUA
	}
	if decision := safeDecision(payload["decision"]); decision != nil {
		record["decision"] = decision
	}
	record["normalized_uncached_input_tokens"] = event.NormalizedUncachedInputTokens
	record["normalized_total_input_tokens"] = event.NormalizedTotalInputTokens
	record["normalized_cache_read_tokens"] = event.NormalizedCacheReadTokens
	record["normalized_cache_creation_tokens"] = event.NormalizedCacheCreationTokens
	if e := enc.Encode(record); e != nil {
		os.Exit(1)
	}
}

func sanitizeClientDescriptor(raw string) string {
	return sanitizeAndTruncateFailSummary(raw, 256)
}

type rawFailHints struct {
	explicitSummary string
	failCode        string
	fallbackError   string
}

func parseRawFailHints(raw string) rawFailHints {
	var root map[string]any
	if err := json.Unmarshal([]byte(raw), &root); err != nil {
		return rawFailHints{}
	}
	var hints rawFailHints
	hints.explicitSummary = firstMapString(root, "fail_summary", "failSummary")
	hints.failCode = firstMapString(root, "fail_code", "failCode")
	if failMap, ok := root["fail"].(map[string]any); ok {
		if hints.explicitSummary == "" {
			hints.explicitSummary = firstMapString(failMap, "summary", "fail_summary", "failSummary")
		}
		if hints.failCode == "" {
			hints.failCode = firstMapString(failMap, "code")
		}
	}
	for _, key := range []string{"error", "error_message", "errorMessage"} {
		val, exists := root[key]
		if !exists || val == nil {
			continue
		}
		switch typed := val.(type) {
		case string:
			if strings.TrimSpace(typed) != "" {
				hints.fallbackError = strings.TrimSpace(typed)
			}
		case map[string]any, []any:
			if encoded, err := json.Marshal(typed); err == nil {
				hints.fallbackError = string(encoded)
			}
		}
		if hints.fallbackError != "" {
			break
		}
	}
	return hints
}

func buildFailSummary(raw string, event usage.Event) string {
	hints := parseRawFailHints(raw)
	failCode := strings.TrimSpace(hints.failCode)
	if failCode == "" {
		failCode = strings.TrimSpace(event.HeaderErrorCode)
	}
	rawBody := strings.TrimSpace(event.FailBody)
	if rawBody == "" {
		rawBody = strings.TrimSpace(hints.fallbackError)
	}
	explicitSummary := strings.TrimSpace(hints.explicitSummary)
	hasErrorStatus := event.FailStatusCode > 0 && (event.FailStatusCode < 200 || event.FailStatusCode >= 400)
	if !event.Failed && !hasErrorStatus && explicitSummary == "" && rawBody == "" && failCode == "" {
		return ""
	}

	var code, msg string
	if explicitSummary != "" {
		code, msg = extractReadableError(explicitSummary, 0)
	}
	if code == "" && msg == "" && rawBody != "" {
		code, msg = extractReadableError(rawBody, 0)
	} else if msg == "" && rawBody != "" {
		bCode, bMsg := extractReadableError(rawBody, 0)
		if code == "" {
			code = bCode
		}
		msg = bMsg
	}

	code = mergeErrorCodes(failCode, code)
	if code == "" && hasErrorStatus {
		code = fmt.Sprintf("http_%d", event.FailStatusCode)
	}

	var combined string
	switch {
	case code != "" && msg != "":
		combined = "[" + code + "] " + msg
	case code != "":
		if hasErrorStatus && code != fmt.Sprintf("http_%d", event.FailStatusCode) {
			combined = fmt.Sprintf("[%s] HTTP %d", code, event.FailStatusCode)
		} else {
			combined = "[" + code + "]"
		}
	case msg != "":
		combined = msg
	case hasErrorStatus:
		combined = fmt.Sprintf("[http_%d] upstream request failed", event.FailStatusCode)
	default:
		combined = "request failed"
	}

	return sanitizeAndTruncateFailSummary(combined, maxFailSummaryLimit)
}

func mergeErrorCodes(primary, secondary string) string {
	primary = sanitizeCodeToken(primary)
	secondary = sanitizeCodeToken(secondary)
	switch {
	case primary == "":
		return secondary
	case secondary == "":
		return primary
	case strings.EqualFold(primary, secondary):
		return secondary
	default:
		return primary + "/" + secondary
	}
}

func sanitizeCodeToken(code string) string {
	code = strings.TrimSpace(code)
	code = strings.Trim(code, "[]")
	return strings.Join(strings.Fields(code), "_")
}

func extractReadableError(input string, depth int) (string, string) {
	if depth > 5 {
		return "", strings.TrimSpace(input)
	}
	trimmed := strings.TrimSpace(input)
	if trimmed == "" {
		return "", ""
	}

	if sub := leadingBracketTagRegex.FindStringSubmatch(trimmed); len(sub) == 3 {
		tag := strings.TrimSpace(sub[1])
		rest := strings.TrimSpace(sub[2])
		if rest == "" {
			return tag, ""
		}
		if _, ok := decodeJSONCandidate(rest); ok {
			innerCode, innerMsg := extractReadableError(rest, depth+1)
			return mergeErrorCodes(tag, innerCode), innerMsg
		}
		return tag, rest
	}

	if parsed, ok := decodeJSONCandidate(trimmed); ok {
		code, msg := extractFromJSONValue(parsed, depth+1)
		if code != "" || msg != "" {
			return code, msg
		}
	}

	// Check for a short text prefix followed by a JSON object/array (e.g., SSE `data: {...}` or `status 429: {...}`).
	withoutSSE := trimmed
	if strings.HasPrefix(strings.ToLower(withoutSSE), "data:") {
		withoutSSE = strings.TrimSpace(withoutSSE[5:])
		if parsed, ok := decodeJSONCandidate(withoutSSE); ok {
			code, msg := extractFromJSONValue(parsed, depth+1)
			if code != "" || msg != "" {
				return code, msg
			}
		}
	}
	for _, openCh := range []string{"{", "["} {
		idx := strings.Index(trimmed, openCh)
		if idx > 0 && idx <= 96 {
			if parsed, ok := decodeJSONCandidate(trimmed[idx:]); ok {
				code, msg := extractFromJSONValue(parsed, depth+1)
				if code != "" || msg != "" {
					return code, msg
				}
			}
		}
	}

	return "", trimmed
}

func decodeJSONCandidate(raw string) (any, bool) {
	trimmed := strings.TrimSpace(raw)
	if len(trimmed) < 2 {
		return nil, false
	}
	first := trimmed[0]
	if first != '{' && first != '[' {
		return nil, false
	}
	dec := json.NewDecoder(strings.NewReader(trimmed))
	dec.UseNumber()
	var parsed any
	if err := dec.Decode(&parsed); err != nil {
		return nil, false
	}
	return parsed, true
}

func extractFromJSONValue(val any, depth int) (string, string) {
	if depth > 6 {
		return "", ""
	}
	switch typed := val.(type) {
	case map[string]any:
		return extractFromErrorMap(typed, depth)
	case []any:
		for _, item := range typed {
			code, msg := extractFromJSONValue(item, depth+1)
			if code != "" || msg != "" {
				return code, msg
			}
		}
	case string:
		return extractReadableError(typed, depth+1)
	}
	return "", ""
}

func extractFromErrorMap(m map[string]any, depth int) (string, string) {
	var code, msg string

	if errVal, exists := m["error"]; exists && errVal != nil {
		switch typed := errVal.(type) {
		case map[string]any:
			code, msg = extractFromErrorMap(typed, depth+1)
		case string:
			code, msg = extractReadableError(typed, depth+1)
		}
	}

	ownCode := extractMapErrorCode(m)
	if code == "" && ownCode != "" {
		code = ownCode
	}

	if msg == "" {
		for _, key := range []string{"message", "msg", "error_description", "errorDescription", "error_message", "errorMessage"} {
			if candidate := firstMapString(m, key); candidate != "" {
				cCode, cMsg := extractReadableError(candidate, depth+1)
				if code == "" && cCode != "" {
					code = cCode
				}
				if cMsg != "" {
					msg = cMsg
				} else {
					msg = candidate
				}
				break
			}
		}
	}

	if detailVal, exists := m["detail"]; exists && detailVal != nil && msg == "" {
		switch typed := detailVal.(type) {
		case string:
			dCode, dMsg := extractReadableError(typed, depth+1)
			if code == "" && dCode != "" {
				code = dCode
			}
			msg = dMsg
		case map[string]any, []any:
			dCode, dMsg := extractFromJSONValue(typed, depth+1)
			if code == "" && dCode != "" {
				code = dCode
			}
			msg = dMsg
		}
	}

	if lastUp, exists := m["last_upstream_error"]; exists && lastUp != nil {
		upCode, upMsg := extractFromJSONValue(lastUp, depth+1)
		upText := formatUpstreamCause(upCode, upMsg)
		if upText != "" {
			if msg == "" {
				msg = upText
				if code == "" && upCode != "" {
					code = upCode
				}
			} else if !containsInsensitive(msg, upText) && (upMsg == "" || !containsInsensitive(msg, upMsg)) {
				msg = msg + " (last error: " + upText + ")"
			}
		}
	}

	if code == "" && msg == "" {
		if reason := firstMapString(m, "reason", "title"); reason != "" {
			msg = reason
		}
	}
	return code, msg
}

func formatUpstreamCause(code, msg string) string {
	code = strings.TrimSpace(code)
	msg = strings.TrimSpace(msg)
	switch {
	case code != "" && msg != "":
		if containsInsensitive(msg, code) {
			return msg
		}
		return code + ": " + msg
	case msg != "":
		return msg
	default:
		return code
	}
}

func containsInsensitive(haystack, needle string) bool {
	if needle == "" {
		return true
	}
	return strings.Contains(strings.ToLower(haystack), strings.ToLower(needle))
}

func extractMapErrorCode(m map[string]any) string {
	var numericFallback string
	for _, key := range []string{"code", "error_code", "errorCode"} {
		val, ok := m[key]
		if !ok || val == nil {
			continue
		}
		s := scalarToString(val)
		if s == "" {
			continue
		}
		if isDigitsOnly(s) {
			if numericFallback == "" {
				numericFallback = s
			}
			continue
		}
		return s
	}
	for _, key := range []string{"status", "type"} {
		s := firstMapString(m, key)
		if s == "" || strings.EqualFold(s, "error") {
			continue
		}
		if isDigitsOnly(s) {
			if numericFallback == "" {
				numericFallback = s
			}
			continue
		}
		return s
	}
	return numericFallback
}

func isDigitsOnly(s string) bool {
	if s == "" {
		return false
	}
	for i := 0; i < len(s); i++ {
		if s[i] < '0' || s[i] > '9' {
			return false
		}
	}
	return true
}

func firstMapString(m map[string]any, keys ...string) string {
	for _, k := range keys {
		if val, ok := m[k]; ok && val != nil {
			if s := scalarToString(val); s != "" {
				return s
			}
		}
	}
	return ""
}

func scalarToString(val any) string {
	switch typed := val.(type) {
	case string:
		return strings.TrimSpace(typed)
	case json.Number:
		return strings.TrimSpace(typed.String())
	case float64:
		if typed == float64(int64(typed)) {
			return strconv.FormatInt(int64(typed), 10)
		}
		return strconv.FormatFloat(typed, 'f', -1, 64)
	case int:
		return strconv.Itoa(typed)
	case int64:
		return strconv.FormatInt(typed, 10)
	default:
		return ""
	}
}

func sanitizeAndTruncateFailSummary(input string, maxLimit int) string {
	if strings.TrimSpace(input) == "" {
		return ""
	}
	// Collapse to single line before and after redaction so multi-line secrets and headers scrub cleanly.
	s := usage.SanitizeCredentialText(input)
	s = summaryURLAuthRegex.ReplaceAllString(s, `${1}[redacted]@`)
	s = summaryQuerySecretRe.ReplaceAllString(s, `${1}[redacted]`)
	s = summaryBearerRegex.ReplaceAllString(s, `${1} [redacted]`)
	s = summaryTokenPrefixRe.ReplaceAllString(s, `[redacted]`)
	s = summaryEmailRegex.ReplaceAllString(s, `[redacted-email]`)

	s = strings.Map(func(r rune) rune {
		if unicode.IsSpace(r) || !unicode.IsGraphic(r) {
			return ' '
		}
		return r
	}, s)
	s = strings.Join(strings.Fields(s), " ")
	return truncateSingleLineSummary(s, maxLimit)
}

func truncateSingleLineSummary(s string, maxLimit int) string {
	if maxLimit <= 0 {
		return ""
	}
	if len(s) <= maxLimit && utf8.RuneCountInString(s) <= maxLimit {
		return s
	}
	if maxLimit <= 3 {
		return s[:maxLimit]
	}
	byteBudget := maxLimit - 3
	runeBudget := maxLimit - 3
	var b strings.Builder
	runes := 0
	for _, r := range s {
		rLen := utf8.RuneLen(r)
		if rLen < 0 {
			rLen = len(string(r))
		}
		if runes+1 > runeBudget || b.Len()+rLen > byteBudget {
			break
		}
		b.WriteRune(r)
		runes++
	}
	return strings.TrimSpace(b.String()) + "..."
}
