package managementv8

import (
	"io"
	"net/http"

	"github.com/MoeForge/moego/json"
	"github.com/gin-gonic/gin"
	coreauth "github.com/router-for-me/CLIProxyAPI/v8/sdk/cliproxy/auth"
)

// PreviewRouting exposes local selection only, never an execution or a session lookup.
func (h *Handler) PreviewRouting(c *gin.Context) {
	c.Header("Cache-Control", "no-store")
	if h == nil || h.authManager == nil || h.authManager.HomeEnabled() {
		c.JSON(http.StatusServiceUnavailable, gin.H{"error": "local routing unavailable"})
		return
	}
	var req coreauth.RoutingPreviewRequest
	decoder := json.NewDecoder(http.MaxBytesReader(c.Writer, c.Request.Body, 1<<20))
	decoder.DisallowUnknownFields()
	if err := decoder.Decode(&req); err != nil || decoder.Decode(new(any)) != io.EOF {
		c.JSON(http.StatusBadRequest, gin.H{"error": "invalid routing preview request"})
		return
	}
	result, err := h.authManager.PreviewRouting(req)
	if err != nil {
		c.JSON(http.StatusBadRequest, gin.H{"error": err.Error()})
		return
	}
	c.JSON(http.StatusOK, result)
}
