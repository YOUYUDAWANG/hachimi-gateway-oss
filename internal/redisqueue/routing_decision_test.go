package redisqueue

import (
	"testing"
	"time"

	"github.com/MoeForge/moego/json"
	"github.com/router-for-me/CLIProxyAPI/v8/sdk/cliproxy/usage"
)

func TestRoutingDecisionQueue(t *testing.T) {
	withEnabledQueue(t, func() {
		m := usage.NewManager(4)
		m.SetQueueSink(&usageQueuePlugin{})
		m.Start(t.Context())
		defer m.Stop()
		want := usage.RoutingDecision{
			Strategy: "weighted-round-robin", Priority: -2, Weight: 3, SessionAffinity: true,
			Reason: "account_switch", ConfigTag: "1234567890abcdef", AccountSwitch: true,
		}
		ctx := usage.WithRoutingDecision(t.Context(), want)
		m.Publish(ctx, usage.Record{Model: "test", Failed: true})
		payload := waitForSinglePayload(t, 2*time.Second)
		var got usage.RoutingDecision
		if err := json.Unmarshal(payload["decision"], &got); err != nil || got != want {
			t.Fatalf("decision = %+v, err = %v", got, err)
		}
		m.Publish(t.Context(), usage.Record{Model: "legacy"})
		requireMissingField(t, waitForSinglePayload(t, 2*time.Second), "decision")
	})
}
