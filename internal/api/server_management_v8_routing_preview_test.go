package api

import (
	"fmt"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"

	"github.com/MoeForge/moego/json"
	"github.com/gin-gonic/gin"
	"github.com/router-for-me/CLIProxyAPI/v8/internal/api/handlers/management"
	"github.com/router-for-me/CLIProxyAPI/v8/internal/api/handlers/managementv8"
	"github.com/router-for-me/CLIProxyAPI/v8/internal/config"
	"github.com/router-for-me/CLIProxyAPI/v8/internal/registry"
	coreauth "github.com/router-for-me/CLIProxyAPI/v8/sdk/cliproxy/auth"
)

// Only registration is supported. Any attempt at dispatch or refresh fails the test.
type previewOnlyExecutor struct{ coreauth.ProviderExecutor }

func (previewOnlyExecutor) Identifier() string { return "codex" }

func TestManagementV8RoutingPreview(t *testing.T) {
	gin.SetMode(gin.TestMode)
	cfg := &config.Config{}
	cfg.RemoteManagement.SecretKey = "configured-secret"
	manager := coreauth.NewManager(nil, &coreauth.FillFirstSelector{}, nil)
	manager.RegisterExecutor(previewOnlyExecutor{})
	const model = "routing-preview-private"
	a := &coreauth.Auth{
		ID: "private-user@example.test.json", FileName: "private-file.json", Provider: "codex",
		Label: "private-label", Status: coreauth.StatusActive,
		Attributes: map[string]string{"api_key": "sk-private", "path": "/private-dir/secret.json"},
		Metadata:   map[string]any{"access_token": "private-token"},
		LastError:  &coreauth.Error{Message: "private-error"},
	}
	reg := registry.GetGlobalRegistry()
	reg.RegisterClient(a.ID, a.Provider, []*registry.ModelInfo{{ID: model}})
	t.Cleanup(func() { reg.UnregisterClient(a.ID) })
	if _, err := manager.Register(coreauth.WithSkipPersist(t.Context()), a); err != nil {
		t.Fatal(err)
	}
	h := management.NewHandler(cfg, "", manager)
	h.SetLocalPassword("test-password")
	s := &Server{cfg: cfg, engine: gin.New(), mgmt: h, mgmtV8: managementv8.NewHandler(manager)}
	s.managementRoutesEnabled.Store(true)
	s.registerManagementRoutes()
	request := func(path, body string, authorized bool, want int) string {
		t.Helper()
		req := httptest.NewRequest(http.MethodPost, path, strings.NewReader(body))
		req.RemoteAddr = "127.0.0.1:1234"
		req.Header.Set("Content-Type", "application/json")
		if authorized {
			req.Header.Set("Authorization", "Bearer test-password")
		}
		rec := httptest.NewRecorder()
		s.engine.ServeHTTP(rec, req)
		if rec.Code != want {
			t.Fatalf("status = %d, want %d: %s", rec.Code, want, rec.Body.String())
		}
		for _, sensitive := range []string{a.ID, a.FileName, a.Label, "sk-private", "private-dir", "private-token", "private-error"} {
			if strings.Contains(rec.Body.String(), sensitive) {
				t.Fatal("routing preview exposed sensitive credential data")
			}
		}
		return rec.Body.String()
	}
	const route = "/v8/management/routing/preview"
	body := fmt.Sprintf(`{"model":%q,"strategy":"weighted-round-robin","pinned_auth_index":%q,"overrides":[{"auth_index":%q,"priority":-4,"weight":3}]}`, model, a.EnsureIndex(), a.Index)
	request(route, body, false, http.StatusUnauthorized)
	request("/v0/management/routing/preview", body, true, http.StatusNotFound)
	var result coreauth.RoutingPreview
	if err := json.Unmarshal([]byte(request(route, body, true, http.StatusOK)), &result); err != nil {
		t.Fatal(err)
	}
	if len(result.Candidates) != 1 || result.Strategy != "weighted-round-robin" || result.Model != model {
		t.Fatalf("unexpected result: %+v", result)
	}
	if c := result.Candidates[0]; !c.Selected || !c.Eligible || c.Share != 1 || c.AuthIndex != a.Index || c.Provider != a.Provider || c.Priority != -4 || c.Weight != 3 {
		t.Fatalf("unexpected candidate: %+v", c)
	}
	for _, bad := range []string{
		`{`, `{}`, `{"model":"  "}`, `{"model":"x"}{}`, `{"model":"x","strategy":"bad"}`,
		`{"model":"x","session_id":"private-token"}`, `{"model":"x","websocket":"true"}`,
		`{"model":"x","overrides":[{"auth_index":"private-token"}]}`,
		fmt.Sprintf(`{"model":"x","overrides":[{"auth_index":%q,"weight":1000001}]}`, a.Index),
		fmt.Sprintf(`{"model":"x","overrides":[{"auth_index":%q,"simulate":"bad"}]}`, a.Index),
		fmt.Sprintf(`{"model":"x","overrides":[{"auth_index":%q},{"auth_index":%q}]}`, a.Index, a.Index),
	} {
		request(route, bad, true, http.StatusBadRequest)
	}
	if raw := request(route, `{"model":"not-a-registered-model"}`, true, http.StatusOK); !strings.Contains(raw, `"failure":"model_not_found"`) {
		t.Fatalf("missing no-route explanation: %s", raw)
	}
	s.managementRoutesEnabled.Store(false)
	request(route, body, true, http.StatusNotFound)
}
