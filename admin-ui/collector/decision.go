package main

import (
	"math"
	"strings"
)

// Restrict the event before it can reach stdout or the durable spool.
// A missing or malformed decision must not discard the usage record.
func safeDecision(value any) map[string]any {
	d, ok := value.(map[string]any)
	if !ok {
		return nil
	}
	switch d["strategy"] {
	case "round-robin", "weighted-round-robin", "fill-first", "custom", "plugin", "antigravity-credits":
	default:
		return nil
	}
	switch d["reason"] {
	case "selected", "pinned", "account_switch", "model_fallback":
	default:
		return nil
	}
	tag, _ := d["config_tag"].(string)
	if len(tag) != 16 || strings.Trim(tag, "0123456789abcdef") != "" {
		return nil
	}
	out := map[string]any{"strategy": d["strategy"], "reason": d["reason"], "config_tag": tag}
	for _, key := range []string{"priority", "weight"} {
		n, ok := d[key].(float64)
		if !ok || math.Abs(n) > 1<<53-1 || math.Trunc(n) != n {
			return nil
		}
		out[key] = int64(n)
	}
	for _, key := range []string{"session_affinity", "account_switch", "model_fallback"} {
		b, ok := d[key].(bool)
		if !ok {
			return nil
		}
		out[key] = b
	}
	return out
}
