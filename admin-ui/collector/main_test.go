package main

import (
	"bytes"
	"encoding/json"
	"strings"
	"testing"
	"unicode/utf8"
)

func emitRecordForTest(t *testing.T, rawMap map[string]any) map[string]any {
	t.Helper()
	rawBytes, err := json.Marshal(rawMap)
	if err != nil {
		t.Fatalf("marshal rawMap: %v", err)
	}
	var buf bytes.Buffer
	emit(json.NewEncoder(&buf), string(rawBytes))
	out := strings.TrimSpace(buf.String())
	if out == "" {
		t.Fatalf("emit produced empty output for %s", string(rawBytes))
	}
	var record map[string]any
	if err := json.Unmarshal([]byte(out), &record); err != nil {
		t.Fatalf("unmarshal emitted record %q: %v", out, err)
	}
	return record
}

func TestEmitSuccessNeverPersistsPromptOrFailSummary(t *testing.T) {
	record := emitRecordForTest(t, map[string]any{
		"request_id": "req-ok-1",
		"timestamp":  "2026-11-11T00:00:00Z",
		"model":      "gpt-5.4",
		"prompt":     "NEVER_STORE_THIS_USER_PROMPT",
		"messages": []map[string]any{
			{"role": "user", "content": "SECRET_CONVERSATION_BODY"},
		},
		"client_ip":       "203.0.113.9",
		"user_agent":      "PrivateClient/1.0",
		"x_forwarded_for": "198.51.100.2",
		"failed":          false,
		// CPA's redisqueue plugin emits status_code=200 inside fail on 200 OK responses.
		"fail": map[string]any{
			"status_code": 200,
			"body":        "",
		},
		"tokens": map[string]any{
			"input_tokens":  120,
			"output_tokens": 30,
			"total_tokens":  150,
		},
	})

	encoded, _ := json.Marshal(record)
	encodedStr := string(encoded)
	for _, forbidden := range []string{
		"NEVER_STORE_THIS_USER_PROMPT",
		"SECRET_CONVERSATION_BODY",
		"203.0.113.9",
		"198.51.100.2",
	} {
		if strings.Contains(encodedStr, forbidden) {
			t.Fatalf("emitted record leaked %q: %s", forbidden, encodedStr)
		}
	}
	if gotUA, _ := record["user_agent"].(string); gotUA != "PrivateClient/1.0" {
		t.Fatalf("expected sanitized user_agent to be preserved, got %q", gotUA)
	}
	if _, hasRaw := record["raw_json"]; hasRaw {
		t.Fatalf("expected raw_json to be omitted, got %v", record["raw_json"])
	}
	if _, hasFailBody := record["fail_body"]; hasFailBody {
		t.Fatalf("expected fail_body to be omitted, got %v", record["fail_body"])
	}
	if gotSummary, _ := record["fail_summary"].(string); gotSummary != "" {
		t.Fatalf("expected empty fail_summary on 200 OK request, got %q", gotSummary)
	}
}

func TestEmitExtractsReadableFailSummaryAcrossFormats(t *testing.T) {
	cases := []struct {
		name string
		raw  map[string]any
		want string
	}{
		{
			name: "openai_cpa_model_not_found",
			raw: map[string]any{
				"timestamp": "2026-11-11T00:01:00Z",
				"model":     "gemini-3.7-flash-high",
				"failed":    true,
				"fail": map[string]any{
					"status_code": 404,
					"body":        `{"error":{"message":"unknown provider for model gemini-3.7-flash-high","type":"invalid_request_error","code":"model_not_found"}}`,
				},
			},
			want: "[model_not_found] unknown provider for model gemini-3.7-flash-high",
		},
		{
			name: "cpa_model_cooldown_with_last_upstream_error_only",
			raw: map[string]any{
				"timestamp": "2026-11-11T00:02:00Z",
				"model":     "gemini-3.8-flash-high",
				"failed":    true,
				"fail": map[string]any{
					"status_code": 429,
					"body":        `{"error":{"code":"model_cooldown","last_upstream_error":{"error":{"code":429,"status":"RESOURCE_EXHAUSTED","message":"You have exhausted your capacity on this model."}}}}`,
				},
			},
			want: "[model_cooldown] RESOURCE_EXHAUSTED: You have exhausted your capacity on this model.",
		},
		{
			name: "cpa_model_cooldown_selector_format_no_duplicate_last_error",
			raw: map[string]any{
				"timestamp": "2026-11-11T00:03:00Z",
				"model":     "claude-opus-4-6",
				"failed":    true,
				"fail": map[string]any{
					"status_code": 429,
					"body":        `{"error":{"code":"model_cooldown","message":"All credentials for model claude-opus-4-6 are cooling down via provider claude (last error: rate_limit_error: You have exhausted your capacity)","last_upstream_error":"rate_limit_error: You have exhausted your capacity","reset_seconds":120}}`,
				},
			},
			want: "[model_cooldown] All credentials for model claude-opus-4-6 are cooling down via provider claude (last error: rate_limit_error: You have exhausted your capacity)",
		},
		{
			name: "gemini_array_envelope_prefers_status_over_numeric_code",
			raw: map[string]any{
				"timestamp": "2026-11-11T00:04:00Z",
				"model":     "gemini-2.5-pro",
				"failed":    true,
				"fail": map[string]any{
					"status_code": 429,
					"body":        `[{"error":{"code":429,"message":"Quota exceeded for quota metric 'Generate Content API requests'","status":"RESOURCE_EXHAUSTED"}}]`,
				},
			},
			want: "[RESOURCE_EXHAUSTED] Quota exceeded for quota metric 'Generate Content API requests'",
		},
		{
			name: "anthropic_error_envelope_with_fail_code_classification",
			raw: map[string]any{
				"timestamp": "2026-11-11T00:05:00Z",
				"model":     "claude-sonnet-4-6",
				"failed":    true,
				"fail": map[string]any{
					"status_code": 429,
					"code":        "force_cooldown",
					"body":        `{"type":"error","error":{"type":"overloaded_error","message":"Overloaded"}}`,
				},
			},
			want: "[force_cooldown/overloaded_error] Overloaded",
		},
		{
			name: "explicit_fail_summary_preserved_when_fail_body_absent",
			raw: map[string]any{
				"timestamp":        "2026-11-11T00:06:00Z",
				"model":            "gpt-5.4",
				"failed":           true,
				"fail_status_code": 502,
				"fail_summary":     "[stream_truncated] upstream closed SSE stream before terminal chunk",
			},
			want: "[stream_truncated] upstream closed SSE stream before terminal chunk",
		},
		{
			name: "status_only_failure_without_body",
			raw: map[string]any{
				"timestamp": "2026-11-11T00:07:00Z",
				"model":     "grok-4",
				"failed":    true,
				"fail": map[string]any{
					"status_code": 504,
					"body":        "",
				},
			},
			want: "[http_504]",
		},
	}

	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			record := emitRecordForTest(t, tc.raw)
			got, _ := record["fail_summary"].(string)
			if got != tc.want {
				t.Fatalf("fail_summary = %q, want %q", got, tc.want)
			}
			if _, hasRaw := record["raw_json"]; hasRaw {
				t.Fatalf("raw_json must not be emitted")
			}
			if _, hasFailBody := record["fail_body"]; hasFailBody {
				t.Fatalf("fail_body must not be emitted")
			}
		})
	}
}

func TestEmitRedactsCredentialsEmailsAndTruncatesTo500(t *testing.T) {
	noisyMessage := strings.Join([]string{
		"Upstream rejected account user.name+tag@example.org",
		"auth=Bearer secret_oauth_token_123456789",
		"openai=sk-proj-AbCdEf1234567890****",
		"google=AIzaSyD-9876543210abcdefGHIJKL",
		"xai=xai-secretTokenValue987654",
		"jwt=eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJzdWIiOiJ1c2VyLTEyMyJ9.SflKxwRJSMeKKF2QT4fwpMeJf36POk6yJV_adQssw5c",
		"client=hg-clientKeySecret123456",
		"url=https://admin:hunter2@api.upstream.local/v1/chat?api_key=PlainQueryKey999",
		"multiline\n\tdetail:\t" + strings.Repeat("超长诊断信息ABC123", 80),
	}, " | ")

	failBodyBytes, _ := json.Marshal(map[string]any{
		"error": map[string]any{
			"code":    "authentication_error",
			"message": noisyMessage,
		},
	})

	record := emitRecordForTest(t, map[string]any{
		"timestamp": "2026-11-11T00:10:00Z",
		"model":     "gpt-5.4",
		"prompt":    "USER_PRIVATE_PROMPT_NEVER_PERSIST",
		"failed":    true,
		"fail": map[string]any{
			"status_code": 401,
			"body":        string(failBodyBytes),
		},
	})

	got, ok := record["fail_summary"].(string)
	if !ok || got == "" {
		t.Fatalf("expected non-empty fail_summary, got %v", record["fail_summary"])
	}
	if !strings.HasPrefix(got, "[authentication_error] ") {
		t.Fatalf("expected [authentication_error] prefix, got %q", got)
	}
	if strings.ContainsAny(got, "\r\n\t") {
		t.Fatalf("expected single-line fail_summary without newlines/tabs, got %q", got)
	}
	if len(got) > 500 || utf8.RuneCountInString(got) > 500 {
		t.Fatalf("expected fail_summary <= 500 bytes and runes, got bytes=%d runes=%d: %q", len(got), utf8.RuneCountInString(got), got)
	}
	if !utf8.ValidString(got) {
		t.Fatalf("expected valid UTF-8 after truncation, got %q", got)
	}
	if !strings.HasSuffix(got, "...") {
		t.Fatalf("expected truncated summary to end with '...', got %q", got)
	}

	leaks := []string{
		"user.name+tag@example.org",
		"example.org",
		"secret_oauth_token_123456789",
		"sk-proj-AbCdEf1234567890",
		"AIzaSyD-9876543210abcdefGHIJKL",
		"xai-secretTokenValue987654",
		"eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9",
		"hg-clientKeySecret123456",
		"admin:hunter2",
		"PlainQueryKey999",
		"USER_PRIVATE_PROMPT_NEVER_PERSIST",
	}
	for _, secret := range leaks {
		if strings.Contains(got, secret) {
			t.Fatalf("fail_summary leaked %q: %s", secret, got)
		}
	}
}
