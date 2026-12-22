package api

import (
	"net/http"
	"net/http/httptest"
	"testing"

	"github.com/router-for-me/CLIProxyAPI/v8/internal/logging"
)

func TestWrapClientTagHandlerPathRewriteAndChineseTag(t *testing.T) {
	var gotPath, gotTag, gotDesc string
	inner := http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		gotPath = r.URL.Path
		gotTag = r.Header.Get(logging.InternalClientTagHeader)
		gotDesc = logging.ComposeClientDescriptor(r)
		w.WriteHeader(http.StatusOK)
	})
	h := wrapClientTagHandler(inner)

	req := httptest.NewRequest(http.MethodPost, "/app/%E8%99%B9%E5%A4%8F:%E4%B8%BB%E8%84%91/v1/chat/completions", nil)
	req.Header.Set("User-Agent", "python-httpx/0.28.1")
	req.Header.Set(logging.InternalClientTagHeader, "spoofed")
	rec := httptest.NewRecorder()
	h.ServeHTTP(rec, req)

	if gotPath != "/v1/chat/completions" {
		t.Fatalf("path = %q, want /v1/chat/completions", gotPath)
	}
	if gotTag != "助手:主脑" {
		t.Fatalf("tag = %q, want 助手:主脑", gotTag)
	}
	if gotDesc != "hg-tag:助手:主脑 | python-httpx/0.28.1" {
		t.Fatalf("desc = %q", gotDesc)
	}
}

func TestWrapClientTagHandlerKeySuffixStrippingAndSpoofProtection(t *testing.T) {
	var gotAuth, gotXApi, gotDesc string
	inner := http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		gotAuth = r.Header.Get("Authorization")
		gotXApi = r.Header.Get("X-Api-Key")
		gotDesc = logging.ComposeClientDescriptor(r)
		w.WriteHeader(http.StatusOK)
	})
	h := wrapClientTagHandler(inner)

	req := httptest.NewRequest(http.MethodPost, "/v1/chat/completions", nil)
	req.Header.Set("Authorization", "Bearer sk-master-12345678#应用甲:曲绘生图")
	req.Header.Set("X-Api-Key", "sk-master-12345678#ignored-second")
	req.Header.Set("User-Agent", "OpenAI/Python 1.50")
	rec := httptest.NewRecorder()
	h.ServeHTTP(rec, req)

	if gotAuth != "Bearer sk-master-12345678" {
		t.Fatalf("Authorization = %q, want stripped key", gotAuth)
	}
	if gotXApi != "sk-master-12345678" {
		t.Fatalf("X-Api-Key = %q, want stripped key", gotXApi)
	}
	if gotDesc != "hg-tag:应用甲:曲绘生图 | OpenAI/Python 1.50" {
		t.Fatalf("desc = %q", gotDesc)
	}
}

func TestWrapClientTagHandlerNeverRewritesManagementPaths(t *testing.T) {
	var gotPath, gotTag string
	inner := http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		gotPath = r.URL.Path
		gotTag = r.Header.Get(logging.InternalClientTagHeader)
		w.WriteHeader(http.StatusOK)
	})
	h := wrapClientTagHandler(inner)

	req := httptest.NewRequest(http.MethodGet, "/app/evil/v0/management/config", nil)
	rec := httptest.NewRecorder()
	h.ServeHTTP(rec, req)

	if gotPath != "/app/evil/v0/management/config" {
		t.Fatalf("management path must not be rewritten, got %q", gotPath)
	}
	if gotTag != "" {
		t.Fatalf("expected empty tag, got %q", gotTag)
	}
}

func TestComposeClientDescriptorFallsBackToXTitleAndUserAgent(t *testing.T) {
	req := httptest.NewRequest(http.MethodPost, "/v1/chat/completions", nil)
	req.Header.Set("X-Title", "Cherry Studio")
	req.Header.Set("User-Agent", "Mozilla/5.0")
	if got := logging.ComposeClientDescriptor(req); got != "hg-hdr:Cherry Studio | Mozilla/5.0" {
		t.Fatalf("desc = %q", got)
	}

	req2 := httptest.NewRequest(http.MethodPost, "/v1/chat/completions", nil)
	req2.Header.Set("User-Agent", "SillyTavern/1.12.5")
	if got := logging.ComposeClientDescriptor(req2); got != "SillyTavern/1.12.5" {
		t.Fatalf("desc2 = %q", got)
	}
}
