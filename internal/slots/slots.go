package slots

import (
	"os"
	"path/filepath"
	"sort"
	"strings"
	"sync"
	"time"

	"github.com/MoeForge/moego/json"
)

const (
	// DefaultRelativePath is the default location of the shared slot catalog under $HOME.
	DefaultRelativePath = ".local/share/hge/model-slots.json"
	// EnvFilePath overrides the slot catalog file path.
	EnvFilePath = "HG_SLOTS_FILE"
	// statCacheTTL limits os.Stat frequency under high concurrency while keeping updates near-instant.
	statCacheTTL = 500 * time.Millisecond
)

// SlotConfig describes one business model slot managed by HGE.
type SlotConfig struct {
	ID        string   `json:"id"`
	System    string   `json:"system,omitempty"`
	Label     string   `json:"label,omitempty"`
	Kind      string   `json:"kind,omitempty"`
	Model     string   `json:"model"`
	Fallbacks []string `json:"fallbacks,omitempty"`
	Enabled   *bool    `json:"enabled,omitempty"`
	UpdatedAt int64    `json:"updated_at,omitempty"`
	// FailFastOnOverload moves to the next fallback on the first temporary upstream
	// overload instead of trying every credential of the current model first.
	FailFastOnOverload bool `json:"fail_fast_on_overload,omitempty"`
}

// IsEnabled reports whether the slot is active (defaults to true when omitted).
func (s SlotConfig) IsEnabled() bool {
	if s.Enabled == nil {
		return true
	}
	return *s.Enabled
}

type slotCatalogFile struct {
	Version int                   `json:"version"`
	Slots   map[string]SlotConfig `json:"slots"`
}

type cacheState struct {
	mu           sync.RWMutex
	overridePath string
	lastStatAt   time.Time
	lastModTime  time.Time
	lastSize     int64
	lastPath     string
	fileExists   bool
	byLowerID    map[string]SlotConfig
	ordered      []SlotConfig
}

var globalCache = &cacheState{}

// SetFilePathForTest overrides the slots JSON file path for deterministic unit tests.
func SetFilePathForTest(path string) {
	globalCache.mu.Lock()
	globalCache.overridePath = strings.TrimSpace(path)
	globalCache.lastStatAt = time.Time{}
	globalCache.lastModTime = time.Time{}
	globalCache.lastSize = 0
	globalCache.lastPath = ""
	globalCache.fileExists = false
	globalCache.byLowerID = nil
	globalCache.ordered = nil
	globalCache.mu.Unlock()
}

// ResetCacheForTest clears the in-memory cache so the next call reloads immediately.
func ResetCacheForTest() {
	globalCache.mu.Lock()
	globalCache.lastStatAt = time.Time{}
	globalCache.lastModTime = time.Time{}
	globalCache.lastSize = 0
	globalCache.fileExists = false
	globalCache.byLowerID = nil
	globalCache.ordered = nil
	globalCache.mu.Unlock()
}

func resolveFilePathLocked() string {
	if globalCache.overridePath != "" {
		return globalCache.overridePath
	}
	if envPath := strings.TrimSpace(os.Getenv(EnvFilePath)); envPath != "" {
		return envPath
	}
	home, err := os.UserHomeDir()
	if err != nil || strings.TrimSpace(home) == "" {
		return ""
	}
	return filepath.Join(home, DefaultRelativePath)
}

func ensureFreshLocked() {
	path := resolveFilePathLocked()
	if path == "" {
		globalCache.byLowerID = nil
		globalCache.ordered = nil
		globalCache.fileExists = false
		return
	}
	now := time.Now()
	if path == globalCache.lastPath && !globalCache.lastStatAt.IsZero() && now.Sub(globalCache.lastStatAt) < statCacheTTL {
		return
	}
	globalCache.lastPath = path
	globalCache.lastStatAt = now

	info, err := os.Stat(path)
	if err != nil {
		globalCache.fileExists = false
		globalCache.lastModTime = time.Time{}
		globalCache.lastSize = 0
		globalCache.byLowerID = nil
		globalCache.ordered = nil
		return
	}
	if globalCache.fileExists && info.ModTime().Equal(globalCache.lastModTime) && info.Size() == globalCache.lastSize {
		return
	}

	raw, err := os.ReadFile(path)
	if err != nil {
		return
	}
	var parsed slotCatalogFile
	if err := json.Unmarshal(raw, &parsed); err != nil {
		return
	}

	byLower := make(map[string]SlotConfig, len(parsed.Slots))
	ordered := make([]SlotConfig, 0, len(parsed.Slots))
	for rawKey, item := range parsed.Slots {
		id := strings.TrimSpace(item.ID)
		if id == "" {
			id = strings.TrimSpace(rawKey)
		}
		if id == "" {
			continue
		}
		item.ID = id
		item.Model = strings.TrimSpace(item.Model)
		cleanedFallbacks := make([]string, 0, len(item.Fallbacks))
		for _, fb := range item.Fallbacks {
			if t := strings.TrimSpace(fb); t != "" {
				cleanedFallbacks = append(cleanedFallbacks, t)
			}
		}
		item.Fallbacks = cleanedFallbacks
		lower := strings.ToLower(id)
		byLower[lower] = item
		ordered = append(ordered, item)
	}
	sort.Slice(ordered, func(i, j int) bool {
		return ordered[i].ID < ordered[j].ID
	})

	globalCache.fileExists = true
	globalCache.lastModTime = info.ModTime()
	globalCache.lastSize = info.Size()
	globalCache.byLowerID = byLower
	globalCache.ordered = ordered
}

// Lookup returns the slot configuration if modelName matches an enabled slot.
func Lookup(modelName string) (SlotConfig, bool) {
	key := strings.ToLower(strings.TrimSpace(modelName))
	if key == "" {
		return SlotConfig{}, false
	}

	globalCache.mu.RLock()
	path := resolveFilePathLocked()
	fresh := path != "" && path == globalCache.lastPath && !globalCache.lastStatAt.IsZero() && time.Since(globalCache.lastStatAt) < statCacheTTL
	if fresh {
		slot, ok := globalCache.byLowerID[key]
		globalCache.mu.RUnlock()
		if !ok || !slot.IsEnabled() || slot.Model == "" {
			return SlotConfig{}, false
		}
		return cloneSlot(slot), true
	}
	globalCache.mu.RUnlock()

	globalCache.mu.Lock()
	ensureFreshLocked()
	slot, ok := globalCache.byLowerID[key]
	globalCache.mu.Unlock()
	if !ok || !slot.IsEnabled() || slot.Model == "" {
		return SlotConfig{}, false
	}
	return cloneSlot(slot), true
}

// ResolveCandidates returns the ordered list of real target models (primary followed by fallbacks)
// for modelName if it matches an enabled slot. Any candidate referencing another slot is skipped
// to avoid cycles.
func ResolveCandidates(modelName string) (slotID string, candidates []string, matched bool) {
	slot, ok := Lookup(modelName)
	if !ok {
		return "", nil, false
	}

	globalCache.mu.RLock()
	allSlots := globalCache.byLowerID
	seen := make(map[string]struct{}, 1+len(slot.Fallbacks))
	addCandidate := func(raw string) {
		m := strings.TrimSpace(raw)
		if m == "" {
			return
		}
		low := strings.ToLower(m)
		if _, isSlot := allSlots[low]; isSlot {
			return
		}
		if _, dup := seen[low]; dup {
			return
		}
		seen[low] = struct{}{}
		candidates = append(candidates, m)
	}
	addCandidate(slot.Model)
	for _, fb := range slot.Fallbacks {
		addCandidate(fb)
	}
	globalCache.mu.RUnlock()

	if len(candidates) == 0 {
		return "", nil, false
	}
	return slot.ID, candidates, true
}

// ResolvePrimary returns the primary real model for modelName when it matches an enabled slot.
func ResolvePrimary(modelName string) (slotID string, primary string, matched bool) {
	slotID, candidates, ok := ResolveCandidates(modelName)
	if !ok || len(candidates) == 0 {
		return "", "", false
	}
	return slotID, candidates[0], true
}

// ListEnabled returns a copy of all enabled slots with a configured primary model, sorted by ID.
func ListEnabled() []SlotConfig {
	globalCache.mu.Lock()
	ensureFreshLocked()
	out := make([]SlotConfig, 0, len(globalCache.ordered))
	for _, item := range globalCache.ordered {
		if item.IsEnabled() && item.Model != "" {
			out = append(out, cloneSlot(item))
		}
	}
	globalCache.mu.Unlock()
	return out
}

func cloneSlot(s SlotConfig) SlotConfig {
	out := s
	if len(s.Fallbacks) > 0 {
		out.Fallbacks = append([]string(nil), s.Fallbacks...)
	}
	if s.Enabled != nil {
		v := *s.Enabled
		out.Enabled = &v
	}
	return out
}
