package management

import (
	"context"
	"encoding/hex"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"sync/atomic"
	"testing"
	"testing/synctest"
	"time"

	"github.com/MoeForge/moego/ojson"
	"github.com/gin-gonic/gin"
	"github.com/router-for-me/CLIProxyAPI/v8/internal/config"
	sdkAuth "github.com/router-for-me/CLIProxyAPI/v8/sdk/auth"
	coreauth "github.com/router-for-me/CLIProxyAPI/v8/sdk/cliproxy/auth"
)

const revisionCredentialsPath = "/v8/management/credentials"

func revisionRouter(h *Handler) http.Handler {
	router := newV8AndV0AuthRouter(h)
	router.PATCH(revisionCredentialsPath+"/fields", func(c *gin.Context) {
		c.Set(ConfigV8ContextKey, true)
		h.PatchAuthFileFields(c)
	})
	return router
}

func readRevisionEntry(t *testing.T, router http.Handler, query string) (ojson.Result, string) {
	t.Helper()
	rec := httptest.NewRecorder()
	router.ServeHTTP(rec, httptest.NewRequest(http.MethodGet, revisionCredentialsPath+query, nil))
	entry := ojson.GetBytes(rec.Body.Bytes(), "files.0")
	revision := entry.Get("fields_revision").String()
	if _, err := hex.DecodeString(revision); rec.Code != http.StatusOK || err != nil || len(revision) != 64 || strings.ToLower(revision) != revision {
		t.Fatalf("GET status %d, invalid fields_revision %q", rec.Code, revision)
	}
	if strings.Contains(rec.Body.String(), "private-value") {
		t.Fatal("GET exposed private credential data")
	}
	return entry, `"` + revision + `"`
}

func patchWithRevision(router http.Handler, fields string, tags ...string) *httptest.ResponseRecorder {
	req := httptest.NewRequest(http.MethodPatch, revisionCredentialsPath+"/fields", strings.NewReader(`{"name":"cred.json",`+fields+`}`))
	req.Header.Set("Content-Type", "application/json")
	for _, tag := range tags {
		req.Header.Add("If-Match", tag)
	}
	rec := httptest.NewRecorder()
	router.ServeHTTP(rec, req)
	return rec
}

func TestV8CredentialFieldsRevisionRoundTrip(t *testing.T) {
	dir := t.TempDir()
	path := filepath.Join(dir, "cred.json")
	store := sdkAuth.NewFileTokenStore()
	store.SetBaseDir(dir)
	manager := coreauth.NewManager(store, nil, nil)
	_, err := manager.Register(t.Context(), &coreauth.Auth{
		ID: "cred.json", FileName: "cred.json", Provider: "codex",
		Attributes: map[string]string{"path": path},
		Metadata: map[string]any{
			"type": "codex", "account_id": "private-value-id", "access_token": "private-value-token",
			"proxy_url": "https://user:private-value@proxy.example", "headers": map[string]any{"X-Key": "private-value"},
		},
	})
	if err != nil {
		t.Fatal(err)
	}
	router := revisionRouter(NewHandlerWithoutConfigFilePath(&config.Config{AuthDir: dir}, manager))
	_, before := readRevisionEntry(t, router, "")
	v0 := httptest.NewRecorder()
	router.ServeHTTP(v0, httptest.NewRequest(http.MethodGet, "/v0/management/auth-files", nil))
	if v0.Code != http.StatusOK || ojson.GetBytes(v0.Body.Bytes(), "files.0.fields_revision").Exists() {
		t.Fatal("unexpected v0 response")
	}

	_, committed, err := manager.Modify(t.Context(), "cred.json", 0, func(a *coreauth.Auth) error {
		a.LastRefreshedAt = time.Now()
		a.Metadata["access_token"] = "private-value-rotated"
		a.Metadata["refresh_token"] = "private-value-new"
		a.Metadata["last_refresh"] = "2026-12-20T00:00:00Z"
		a.Quota.Exceeded = true
		a.Unavailable = true
		a.NextRetryAfter = time.Now().Add(time.Minute)
		return nil
	})
	if err != nil || !committed {
		t.Fatalf("runtime update: committed=%v, err=%v", committed, err)
	}
	if _, got := readRevisionEntry(t, router, "?page=1&page_size=1"); got != before {
		t.Fatal("runtime changes invalidated the revision")
	}
	for _, bad := range []string{"", "W/" + before, strings.Trim(before, `"`), `"private-value"`} {
		rec := patchWithRevision(router, `"weight":1`, bad)
		if rec.Code != http.StatusPreconditionFailed || strings.Contains(rec.Body.String(), "private-value") {
			t.Fatalf("invalid tag: status %d or leaked data", rec.Code)
		}
	}
	if rec := patchWithRevision(router, `"priority":-9,"weight":0`, before); rec.Code != http.StatusOK {
		t.Fatalf("edit: status %d", rec.Code)
	}
	edited, after := readRevisionEntry(t, router, "?name=cred.json")
	if after == before || edited.Get("priority").Raw != "-9" || edited.Get("weight").Raw != "0" {
		t.Fatal("GET did not reflect the edit, including explicit zero weight")
	}
	if rec := patchWithRevision(router, `"priority":0,"weight":null`, after); rec.Code != http.StatusOK {
		t.Fatalf("restore: status %d", rec.Code)
	}
	restored, restoredTag := readRevisionEntry(t, router, "")
	raw, err := os.ReadFile(path)
	if err != nil {
		t.Fatal(err)
	}
	if restoredTag == after || restored.Get("priority").Raw != "0" || restored.Get("weight").Exists() ||
		ojson.GetBytes(raw, "priority").Raw != "0" || ojson.GetBytes(raw, "weight").Exists() {
		t.Fatal("GET or file did not restore priority zero and an unset weight")
	}
	disk := revisionRouter(NewHandlerWithoutConfigFilePath(&config.Config{AuthDir: dir}, nil))
	if _, diskTag := readRevisionEntry(t, disk, ""); diskTag != restoredTag {
		t.Fatal("disk fallback disagrees with the manager after restore")
	}
	if rec := patchWithRevision(router, `"weight":7`); rec.Code != http.StatusOK {
		t.Fatalf("unconditional edit: status %d", rec.Code)
	}
	if row, tag := readRevisionEntry(t, router, ""); row.Get("weight").Raw != "7" || tag == restoredTag {
		t.Fatal("unconditional weight edit missing from GET")
	}
	manager.Remove(t.Context(), "cred.json")
	if rec := patchWithRevision(router, `"priority":4`, restoredTag); rec.Code != http.StatusPreconditionFailed {
		t.Fatalf("conditional edit after removal: status %d", rec.Code)
	}
}

func TestV8CredentialFieldsRevisionIdentityAndSettings(t *testing.T) {
	manager := coreauth.NewManager(nil, nil, nil)
	_, err := manager.Register(t.Context(), &coreauth.Auth{
		ID: "cred.json", FileName: "cred.json", Provider: "codex",
		Attributes: map[string]string{"runtime_only": "true"},
		Metadata:   map[string]any{"type": "codex", "account_id": "first"},
	})
	if err != nil {
		t.Fatal(err)
	}
	router := revisionRouter(NewHandlerWithoutConfigFilePath(&config.Config{}, manager))
	_, tag := readRevisionEntry(t, router, "")
	for _, change := range []string{
		`"account_id":"replacement"`, `"priority":3`, `"prefix":"team"`,
		`"proxy_url":"http://user:private-value@proxy.example"`, `"excluded_models":["model-a"]`,
		`"note":"test"`, `"headers":{"X-One":"private-value","X-Two":"two"}`,
	} {
		if rec := patchWithRevision(router, change, tag); rec.Code != http.StatusOK {
			t.Fatalf("edit %s: status %d", change, rec.Code)
		}
		_, next := readRevisionEntry(t, router, "")
		if next == tag || patchWithRevision(router, `"weight":2`, tag).Code != http.StatusPreconditionFailed {
			t.Fatalf("stale tag still usable after %s", change)
		}
		tag = next
	}
}

func TestV8CredentialFieldsRevisionConcurrentPatch(t *testing.T) {
	dir := t.TempDir()
	h := NewHandlerWithoutConfigFilePath(&config.Config{AuthDir: dir}, nil)
	router := revisionRouter(h)
	synctest.Test(t, func(t *testing.T) {
		store := &blockingPatchAuthStore{}
		manager := coreauth.NewManager(store, nil, nil)
		h.authManager = manager
		_, err := manager.Register(t.Context(), &coreauth.Auth{
			ID: "cred.json", FileName: "cred.json", Provider: "codex",
			Attributes: map[string]string{"path": filepath.Join(dir, "cred.json")},
			Metadata:   map[string]any{"type": "codex"},
		})
		if err != nil {
			t.Fatal(err)
		}
		var hooks atomic.Int32
		h.postAuthPersistHook = func(context.Context, *coreauth.Auth) error {
			hooks.Add(1)
			return nil
		}
		_, tag := readRevisionEntry(t, router, "")
		store.entered, store.release = make(chan struct{}), make(chan struct{})
		first, second := make(chan int, 1), make(chan int, 1)
		go func() { first <- patchWithRevision(router, `"weight":4`, tag).Code }()
		<-store.entered
		// Let the second request look up the old snapshot while the first save is blocked.
		go func() { second <- patchWithRevision(router, `"priority":8`, tag).Code }()
		synctest.Wait()
		close(store.release)
		if a, b := <-first, <-second; a != http.StatusOK || b != http.StatusPreconditionFailed || hooks.Load() != 1 {
			t.Fatalf("statuses %d, %d; hooks %d; want 200, 412 and one hook", a, b, hooks.Load())
		}
		row, next := readRevisionEntry(t, router, "")
		stored := sdkAuth.ReadCredentialFields(store.savedAuth("cred.json"))
		if next == tag || row.Get("weight").Raw != "4" || row.Get("priority").Exists() ||
			stored.Weight == nil || *stored.Weight != 4 || stored.Priority != nil {
			t.Fatal("only the winning PATCH should be visible and persisted")
		}
	})
}
