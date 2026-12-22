package main

import (
	"reflect"
	"testing"
)

func TestEmitDecisionAllowlist(t *testing.T) {
	raw := map[string]any{"timestamp": "2026-12-01T12:00:00Z", "model": "m", "request_id": "r"}
	legacy := emitRecordForTest(t, raw)
	if _, ok := legacy["decision"]; ok {
		t.Fatal("legacy decision was synthesized")
	}
	d := map[string]any{
		"strategy": "weighted-round-robin", "priority": float64(-2), "weight": float64(3),
		"session_affinity": true, "reason": "account_switch", "config_tag": "1234567890abcdef",
		"model_fallback": false, "account_switch": true, "raw_auth_id": "DROP",
	}
	raw["decision"] = d
	out := emitRecordForTest(t, raw)
	delete(d, "raw_auth_id")
	if !reflect.DeepEqual(out["decision"], d) || out["event_hash"] != legacy["event_hash"] {
		t.Fatalf("unexpected decision or deduplication identity: %#v", out)
	}
	for field, bad := range map[string]any{
		"strategy": []string{"raw"}, "priority": 0.5, "weight": "3", "config_tag": "secret",
		"session_affinity": nil, "reason": "guess", "model_fallback": "false", "account_switch": 1,
	} {
		old := d[field]
		d[field] = bad
		out = emitRecordForTest(t, raw)
		if _, ok := out["decision"]; ok || out["event_hash"] != legacy["event_hash"] {
			t.Errorf("malformed %s corrupted event or reached the spool", field)
		}
		d[field] = old
	}
}
