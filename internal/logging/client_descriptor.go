package logging

import (
	"net/http"
	"net/url"
	"strings"
	"unicode"
)

// InternalClientTagHeader is populated exclusively by the gateway's ingress
// client-tag middleware after stripping any external header of the same name.
const InternalClientTagHeader = "X-Hg-Internal-Client-Tag"

const (
	maxClientTagRunes = 64
	maxDescriptorLen  = 256
)

// SanitizeClientTag normalizes an explicit client tag (from /app/<tag>/...,
// key#<tag>, or X-HG-App) into a safe single-line identifier without secrets.
func SanitizeClientTag(raw string) string {
	s := strings.TrimSpace(raw)
	if s == "" {
		return ""
	}
	if decoded, err := url.PathUnescape(s); err == nil && decoded != "" {
		s = strings.TrimSpace(decoded)
	}
	var b strings.Builder
	b.Grow(len(s))
	runes := 0
	for _, r := range s {
		if r < 0x20 || r == 0x7f || r == '|' || unicode.IsControl(r) {
			continue
		}
		if unicode.IsSpace(r) {
			b.WriteByte(' ')
		} else {
			b.WriteRune(r)
		}
		runes++
		if runes >= maxClientTagRunes {
			break
		}
	}
	out := strings.TrimSpace(b.String())
	if out == "" {
		return ""
	}
	low := strings.ToLower(out)
	if strings.Contains(low, "bearer ") || strings.HasPrefix(low, "sk-") || strings.HasPrefix(low, "hg-") || strings.HasPrefix(low, "eyj") {
		return ""
	}
	return out
}

// ComposeClientDescriptor builds a compact, privacy-safe descriptor stored in
// ClientRequestMetadata.UserAgent so downstream callers can be attributed
// without requiring a separate API key per project.
func ComposeClientDescriptor(r *http.Request) string {
	if r == nil {
		return ""
	}
	rawUA := sanitizeSingleLine(r.UserAgent(), 160)

	tag := SanitizeClientTag(r.Header.Get(InternalClientTagHeader))
	if tag == "" {
		app := SanitizeClientTag(r.Header.Get("X-HG-App"))
		purpose := SanitizeClientTag(r.Header.Get("X-HG-Purpose"))
		if app != "" && purpose != "" {
			tag = app + ":" + purpose
		} else if app != "" {
			tag = app
		} else if purpose != "" {
			tag = ":" + purpose
		}
	}
	if tag != "" {
		if rawUA != "" {
			return truncateUTF8("hg-tag:"+tag+" | "+rawUA, maxDescriptorLen)
		}
		return truncateUTF8("hg-tag:"+tag, maxDescriptorLen)
	}

	title := SanitizeClientTag(r.Header.Get("X-Title"))
	if title == "" {
		title = SanitizeClientTag(r.Header.Get("X-OpenRouter-Title"))
	}
	if title != "" {
		if rawUA != "" {
			return truncateUTF8("hg-hdr:"+title+" | "+rawUA, maxDescriptorLen)
		}
		return truncateUTF8("hg-hdr:"+title, maxDescriptorLen)
	}

	return truncateUTF8(rawUA, maxDescriptorLen)
}

func sanitizeSingleLine(s string, maxBytes int) string {
	s = strings.TrimSpace(s)
	if s == "" {
		return ""
	}
	var b strings.Builder
	b.Grow(len(s))
	lastSpace := false
	for _, r := range s {
		if r < 0x20 || r == 0x7f || unicode.IsControl(r) {
			if !lastSpace {
				b.WriteByte(' ')
				lastSpace = true
			}
			continue
		}
		if unicode.IsSpace(r) {
			if !lastSpace {
				b.WriteByte(' ')
				lastSpace = true
			}
			continue
		}
		lastSpace = false
		b.WriteRune(r)
	}
	return truncateUTF8(strings.TrimSpace(b.String()), maxBytes)
}

func truncateUTF8(s string, maxBytes int) string {
	if maxBytes <= 0 || len(s) <= maxBytes {
		return s
	}
	cut := maxBytes
	for cut > 0 && (s[cut]&0xc0) == 0x80 {
		cut--
	}
	return strings.TrimSpace(s[:cut])
}
