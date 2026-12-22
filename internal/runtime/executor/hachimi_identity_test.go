package executor

import (
	"net/http"
	"testing"

	"github.com/router-for-me/CLIProxyAPI/v8/internal/buildinfo"
	cliproxyauth "github.com/router-for-me/CLIProxyAPI/v8/sdk/cliproxy/auth"
)

func TestHachimiKimiIdentityPreservesCredentialsAndStreaming(t *testing.T) {
	t.Setenv("HOME", t.TempDir())
	for _, stream := range []bool{false, true} {
		r, err := http.NewRequest(http.MethodPost, "http://127.0.0.1/unused", nil)
		if err != nil {
			t.Fatal(err)
		}
		auth := &cliproxyauth.Auth{Metadata: map[string]any{"device_id": "existing-device-id"}}
		applyKimiHeadersWithAuth(r, "synthetic-token", stream, auth)
		for key, want := range map[string]string{
			"User-Agent":      buildinfo.UserAgent(),
			"X-Msh-Platform":  buildinfo.ProductName,
			"X-Msh-Version":   buildinfo.ProductVersion,
			"Authorization":   "Bearer synthetic-token",
			"X-Msh-Device-Id": "existing-device-id",
		} {
			if got := r.Header.Get(key); got != want {
				t.Errorf("%s = %q, want %q", key, got, want)
			}
		}
		wantAccept := "application/json"
		if stream {
			wantAccept = "text/event-stream"
		}
		if r.Header.Get("Accept") != wantAccept {
			t.Fatal("stream negotiation changed")
		}
	}
}
