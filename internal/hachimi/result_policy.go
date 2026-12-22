// Package hachimi provides Hachimi Gateway extensions wired cleanly onto
// upstream CLIProxyAPI extension hooks so upstream merges stay conflict-free.
package hachimi

import (
	"context"
	"errors"
	"net/http"
	"strings"
	"time"

	"github.com/router-for-me/CLIProxyAPI/v8/internal/clienterror"
	coreauth "github.com/router-for-me/CLIProxyAPI/v8/sdk/cliproxy/auth"
)

const (
	ambiguousForbiddenMaxCooldown = 15 * time.Second
	modelNotFoundMaxCooldown      = 2 * time.Minute
	transientRateLimitCooldown    = 15 * time.Second
	dailyQuotaCapCooldown         = 5 * time.Minute
)

var preservedErrorCodes = map[string]struct{}{
	coreauth.ErrorCodeForceCooldown:                 {},
	"tos_violation":                                 {},
	coreauth.ClaudeAccountOnHoldErrorCode:           {},
	"validation_required":                           {},
	"antigravity_terminal_oauth_grant":              {},
	coreauth.ErrorCodeTerminalUnauthorized:          {},
	coreauth.ErrorCodeRequestScoped:                 {},
	coreauth.ErrorCodeConnectionLifecycle:           {},
	coreauth.ErrorCodeTransientTransport:            {},
	coreauth.ErrorCodeStreamTruncated:               {},
	coreauth.ErrorCodeImageGenerationDisabled:       {},
	coreauth.ErrorCodeAntigravityAICodeScopeMissing: {},
	coreauth.ErrorCodeAlternateTokenUnauthorized:    {},
	coreauth.ErrorCodeUnclassifiedUnauthorized:      {},
	coreauth.ErrorCodeAntigravityTOSPoolPaused:      {},
	coreauth.ErrorCodeHomeExecutorPluginUnavailable: {},
	coreauth.ErrorCodeTransientRateLimit:            {},
}

// NewResultPolicy returns Hachimi Gateway's anti-false-ban ResultPolicy.
// It normalizes upstream failures before MarkResult applies cooldowns so
// request-level refusals, local tunnel drops, CF 524 timeouts, ambiguous WAF
// 403s, non-model 404s, and unhinted RPM 429 bursts never lock out healthy models.
func NewResultPolicy() coreauth.ResultPolicy {
	return coreauth.ResultPolicyFunc(applyResultPolicy)
}

func applyResultPolicy(_ context.Context, result coreauth.Result) coreauth.Result {
	if result.Success || result.Error == nil {
		return result
	}
	if _, keep := preservedErrorCodes[result.Error.Code]; keep {
		return result
	}

	msg := strings.TrimSpace(result.Error.Message)
	lower := strings.ToLower(msg)
	if hasTerminalOrChallengeText(lower) {
		return result
	}

	status := result.Error.HTTPStatus
	if status <= 0 {
		status = clienterror.HTTPStatusFromError(result.Error)
	}

	// Rule A: Local edge/tunnel EOF wrapped as 5xx or Cloudflare 524 slow-read timeout
	// does not indicate an unhealthy credential or model; skip cooldown completely.
	if isEdgeTunnelOrCF524Timeout(status, lower) {
		errCopy := result.Error.Clone()
		errCopy.Code = coreauth.ErrorCodeConnectionLifecycle
		result.Error = errCopy
		result.CredentialScope = false
		result.RetryAfter = nil
		return result
	}

	switch status {
	case http.StatusForbidden:
		return applyForbiddenPolicy(result, msg)
	case http.StatusNotFound:
		return applyNotFoundPolicy(result, msg, lower)
	case http.StatusTooManyRequests:
		return applyTooManyRequestsPolicy(result, lower)
	default:
		return result
	}
}

func applyForbiddenPolicy(result coreauth.Result, msg string) coreauth.Result {
	if clienterror.IsRequestFault(http.StatusForbidden, faultInspectError(msg, result.Error)) {
		errCopy := result.Error.Clone()
		errCopy.Code = coreauth.ErrorCodeRequestScoped
		result.Error = errCopy
		result.CredentialScope = false
		result.RetryAfter = nil
		return result
	}
	if clienterror.IsConfirmedAccountOrBillingForbiddenText(msg) {
		return result
	}
	result.CredentialScope = false
	capRetryAfter(&result, ambiguousForbiddenMaxCooldown)
	return result
}

func applyNotFoundPolicy(result coreauth.Result, msg, lower string) coreauth.Result {
	if clienterror.IsRequestFault(http.StatusNotFound, faultInspectError(msg, result.Error)) || !isModelNotFound404(lower) {
		errCopy := result.Error.Clone()
		errCopy.Code = coreauth.ErrorCodeRequestScoped
		result.Error = errCopy
		result.CredentialScope = false
		result.RetryAfter = nil
		return result
	}
	result.CredentialScope = false
	capRetryAfter(&result, modelNotFoundMaxCooldown)
	return result
}

func applyTooManyRequestsPolicy(result coreauth.Result, lower string) coreauth.Result {
	if result.RetryAfter != nil && *result.RetryAfter > 0 {
		return result
	}
	if isDailyOrPlanQuotaText(lower) {
		d := dailyQuotaCapCooldown
		result.RetryAfter = &d
		return result
	}
	errCopy := result.Error.Clone()
	errCopy.Code = coreauth.ErrorCodeTransientRateLimit
	result.Error = errCopy
	result.CredentialScope = false
	d := transientRateLimitCooldown
	result.RetryAfter = &d
	return result
}

func faultInspectError(msg string, fallback *coreauth.Error) error {
	if msg != "" {
		return errors.New(msg)
	}
	return fallback
}

func capRetryAfter(result *coreauth.Result, ceiling time.Duration) {
	if result.RetryAfter == nil || *result.RetryAfter <= 0 || *result.RetryAfter > ceiling {
		d := ceiling
		result.RetryAfter = &d
	}
}

func hasTerminalOrChallengeText(lower string) bool {
	for _, marker := range []string{
		"invalid_grant",
		"refresh_token_reused",
		"your credit balance is too low",
		"account_on_hold",
		"tos_violation",
	} {
		if strings.Contains(lower, marker) {
			return true
		}
	}
	isHTML := strings.Contains(lower, "<!doctype html") || strings.Contains(lower, "<html")
	return isHTML && (strings.Contains(lower, "just a moment") || strings.Contains(lower, "cloudflare") || strings.Contains(lower, "cf-chl-"))
}

func isEdgeTunnelOrCF524Timeout(status int, lower string) bool {
	if status == 524 {
		return true
	}
	switch status {
	case http.StatusInternalServerError, http.StatusBadGateway, http.StatusServiceUnavailable, http.StatusGatewayTimeout, 522:
	default:
		return false
	}
	if !strings.Contains(lower, "edge upstream error:") {
		return false
	}
	for _, marker := range []string{"eof", "connection reset", "broken pipe", "connection refused", "use of closed network connection"} {
		if strings.Contains(lower, marker) {
			return true
		}
	}
	return false
}

func isModelNotFound404(lower string) bool {
	for _, marker := range []string{"model_not_found", "unknown_model", "model_does_not_exist", "model_not_exist", "publisher model", "no such model", "unknown model"} {
		if strings.Contains(lower, marker) {
			return true
		}
	}
	if strings.Contains(lower, "thread state") || strings.Contains(lower, "previous_response") || strings.Contains(lower, "item with id") {
		return false
	}
	if !strings.Contains(lower, "model") {
		return false
	}
	for _, phrase := range []string{"not found", "does not exist", "doesn't exist", "not exist", "is unknown"} {
		if strings.Contains(lower, phrase) {
			return true
		}
	}
	return false
}

func isDailyOrPlanQuotaText(lower string) bool {
	for _, marker := range []string{
		"usage_limit_reached",
		"free-models-per-day",
		"daily limit",
		"per-day",
		"per day",
		"monthly limit",
		"credits are required",
		"insufficient_quota",
		"exceeded your current quota",
		"check your plan and billing",
	} {
		if strings.Contains(lower, marker) {
			return true
		}
	}
	return false
}
