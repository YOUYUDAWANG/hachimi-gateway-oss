package api

import (
	"net/http"
	"net/url"
	"strings"

	"github.com/gin-gonic/gin"
	"github.com/router-for-me/CLIProxyAPI/v8/internal/logging"
)

const clientTagPathPrefix = "/app/"

var clientTagAllowedSuffixes = []string{
	"/v1",
	"/v1/",
	"/v1beta/",
	"/openai/v1/",
	"/responses",
}

// wrapClientTagHandler allows callers to identify themselves with a single
// shared API key either via path prefix (/app/<tag>/v1/...) or key suffix
// (<api-key>#<tag>), stripping the tag before Gin routing and authentication.
func wrapClientTagHandler(next http.Handler) http.Handler {
	if next == nil {
		return nil
	}
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r != nil {
			applyClientTagExtraction(r)
		}
		next.ServeHTTP(w, r)
	})
}

func clientTagGinMiddleware() gin.HandlerFunc {
	return func(c *gin.Context) {
		if c != nil && c.Request != nil && c.Request.Header.Get(logging.InternalClientTagHeader) == "" {
			applyClientTagKeyStripping(c.Request)
		}
		c.Next()
	}
}

func applyClientTagExtraction(r *http.Request) {
	// Never trust client-supplied internal header.
	r.Header.Del(logging.InternalClientTagHeader)

	var tag string
	if pathTag, rewrittenPath, rewrittenRaw, ok := rewriteClientTagPath(r.URL); ok {
		tag = pathTag
		r.URL.Path = rewrittenPath
		r.URL.RawPath = rewrittenRaw
	}
	if keyTag := applyClientTagKeyStripping(r); keyTag != "" && tag == "" {
		tag = keyTag
	}
	if tag != "" {
		r.Header.Set(logging.InternalClientTagHeader, tag)
	}
}

func rewriteClientTagPath(u *url.URL) (tag string, newPath string, newRawPath string, ok bool) {
	if u == nil {
		return "", "", "", false
	}
	p := u.Path
	if !strings.HasPrefix(p, clientTagPathPrefix) {
		return "", "", "", false
	}
	rest := p[len(clientTagPathPrefix):]
	slash := strings.IndexByte(rest, '/')
	if slash <= 0 {
		return "", "", "", false
	}
	rawSeg := rest[:slash]
	after := rest[slash:]
	if !isAllowedClientTagSuffix(after) {
		return "", "", "", false
	}
	cleanTag := logging.SanitizeClientTag(rawSeg)
	if cleanTag == "" {
		return "", "", "", false
	}
	rewrittenRaw := ""
	if u.RawPath != "" && strings.HasPrefix(u.RawPath, clientTagPathPrefix) {
		rawRest := u.RawPath[len(clientTagPathPrefix):]
		if rs := strings.IndexByte(rawRest, '/'); rs > 0 {
			rewrittenRaw = rawRest[rs:]
		}
	}
	return cleanTag, after, rewrittenRaw, true
}

func isAllowedClientTagSuffix(after string) bool {
	for _, prefix := range clientTagAllowedSuffixes {
		if prefix == "/v1" || prefix == "/responses" {
			if after == prefix || strings.HasPrefix(after, prefix+"/") {
				return true
			}
			continue
		}
		if strings.HasPrefix(after, prefix) {
			return true
		}
	}
	return false
}

func applyClientTagKeyStripping(r *http.Request) string {
	var foundTag string
	setIfEmpty := func(t string) {
		if foundTag == "" && t != "" {
			foundTag = t
		}
	}

	if auth := r.Header.Get("Authorization"); auth != "" {
		if stripped, tag, changed := splitAuthHeaderTag(auth); changed {
			r.Header.Set("Authorization", stripped)
			setIfEmpty(tag)
		}
	}
	for _, hdr := range []string{"X-Api-Key", "X-Goog-Api-Key"} {
		if val := r.Header.Get(hdr); val != "" {
			if base, tag, changed := splitKeyTag(val); changed {
				r.Header.Set(hdr, base)
				setIfEmpty(tag)
			}
		}
	}
	if r.URL != nil && r.URL.RawQuery != "" {
		q := r.URL.Query()
		qChanged := false
		for _, param := range []string{"key", "auth_token"} {
			if val := q.Get(param); val != "" {
				if base, tag, changed := splitKeyTag(val); changed {
					q.Set(param, base)
					qChanged = true
					setIfEmpty(tag)
				}
			}
		}
		if qChanged {
			r.URL.RawQuery = q.Encode()
		}
	}

	if foundTag != "" && r.Header.Get(logging.InternalClientTagHeader) == "" {
		r.Header.Set(logging.InternalClientTagHeader, foundTag)
	}
	return foundTag
}

func splitAuthHeaderTag(header string) (string, string, bool) {
	parts := strings.SplitN(header, " ", 2)
	if len(parts) == 2 && strings.EqualFold(parts[0], "Bearer") {
		base, tag, changed := splitKeyTag(strings.TrimSpace(parts[1]))
		if !changed {
			return header, "", false
		}
		return parts[0] + " " + base, tag, true
	}
	base, tag, changed := splitKeyTag(header)
	if !changed {
		return header, "", false
	}
	return base, tag, true
}

func splitKeyTag(raw string) (base string, tag string, changed bool) {
	idx := strings.IndexByte(raw, '#')
	if idx < 8 || idx >= len(raw)-1 {
		return raw, "", false
	}
	left := strings.TrimSpace(raw[:idx])
	if len(left) < 8 {
		return raw, "", false
	}
	right := logging.SanitizeClientTag(raw[idx+1:])
	if right == "" {
		return raw, "", false
	}
	return left, right, true
}
