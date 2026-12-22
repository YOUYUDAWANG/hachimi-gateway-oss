package openai

import (
	"encoding/json"
	"io"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

type fishUpstreamCapture struct {
	calls     int
	model     string
	auth      string
	auths     []string
	body      map[string]any
	status    int
	statusSeq []int
	resp      []byte
	respSeq   [][]byte
	ctype     string
}

func newFishUpstream(t *testing.T, capture *fishUpstreamCapture) {
	t.Helper()
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		capture.calls++
		capture.model = r.Header.Get("model")
		capture.auth = r.Header.Get("Authorization")
		capture.auths = append(capture.auths, capture.auth)
		raw, _ := io.ReadAll(r.Body)
		_ = json.Unmarshal(raw, &capture.body)
		if capture.ctype != "" {
			w.Header().Set("Content-Type", capture.ctype)
		}
		status := capture.status
		if len(capture.statusSeq) > 0 {
			idx := capture.calls - 1
			if idx >= len(capture.statusSeq) {
				idx = len(capture.statusSeq) - 1
			}
			status = capture.statusSeq[idx]
		}
		if status == 0 {
			status = http.StatusOK
		}
		resp := capture.resp
		if len(capture.respSeq) > 0 {
			idx := capture.calls - 1
			if idx >= len(capture.respSeq) {
				idx = len(capture.respSeq) - 1
			}
			resp = capture.respSeq[idx]
		}
		w.WriteHeader(status)
		_, _ = w.Write(resp)
	}))
	t.Cleanup(srv.Close)
	old := fishSpeechUpstreamURL
	fishSpeechUpstreamURL = srv.URL
	t.Cleanup(func() { fishSpeechUpstreamURL = old })
}

func setFishKeyFile(t *testing.T, content string) {
	t.Helper()
	dir := t.TempDir()
	path := filepath.Join(dir, "fish-audio.env")
	if err := os.WriteFile(path, []byte(content), 0o600); err != nil {
		t.Fatal(err)
	}
	t.Setenv(fishSpeechKeyEnv, "")
	t.Setenv(fishSpeechKeyFileEnv, path)
}

func TestFishSpeechFreeModelsForwarded(t *testing.T) {
	for _, model := range []string{"s3-pro-free", "s2.1-pro-free", "fish/s3-pro-free"} {
		t.Run(model, func(t *testing.T) {
			capture := &fishUpstreamCapture{resp: []byte("ID3fishaudio"), ctype: "audio/mpeg"}
			newFishUpstream(t, capture)
			setFishKeyFile(t, "# comment\nexport FISH_AUDIO_API_KEY=\"test-fish-key\"\n")
			handler, _ := newSpeechRoutingTestHandlers(t, &speechCaptureExecutor{})

			resp := performSpeechRoutingRequest(t, "/v1/audio/speech", `{"model":"`+model+`","input":"你好","voice":"abc123voice","response_format":"mp3"}`, handler.AudioSpeech)
			if resp.Code != http.StatusOK {
				t.Fatalf("status = %d: %s", resp.Code, resp.Body.String())
			}
			if resp.Body.String() != "ID3fishaudio" {
				t.Fatalf("body = %q", resp.Body.String())
			}
			if capture.calls != 1 {
				t.Fatalf("upstream calls = %d", capture.calls)
			}
			if capture.model != fishSpeechModelName(model) {
				t.Fatalf("upstream model header = %q", capture.model)
			}
			if capture.auth != "Bearer test-fish-key" {
				t.Fatalf("upstream auth header not set from key file")
			}
			if capture.body["text"] != "你好" || capture.body["format"] != "mp3" || capture.body["reference_id"] != "abc123voice" {
				t.Fatalf("upstream body = %v", capture.body)
			}
			if ct := resp.Header().Get("Content-Type"); !strings.HasPrefix(ct, "audio/mpeg") {
				t.Fatalf("content-type = %q", ct)
			}
		})
	}
}

func TestFishSpeechPaidModelsRejectedLocally(t *testing.T) {
	for _, model := range []string{"s1", "s1-mini", "speech-1.6", "speech-1.5", "s2-pro", "s3-pro", "s3.0-free", "fish/s1"} {
		t.Run(model, func(t *testing.T) {
			capture := &fishUpstreamCapture{resp: []byte("should-not-be-called")}
			newFishUpstream(t, capture)
			setFishKeyFile(t, "FISH_AUDIO_API_KEY=test-fish-key\n")
			handler, _ := newSpeechRoutingTestHandlers(t, &speechCaptureExecutor{})

			resp := performSpeechRoutingRequest(t, "/v1/audio/speech", `{"model":"`+model+`","input":"hello"}`, handler.AudioSpeech)
			if resp.Code != http.StatusBadRequest {
				t.Fatalf("status = %d, want 400: %s", resp.Code, resp.Body.String())
			}
			if !strings.Contains(resp.Body.String(), "free Fish Audio models") {
				t.Fatalf("unexpected error body: %s", resp.Body.String())
			}
			if capture.calls != 0 {
				t.Fatalf("paid model reached upstream")
			}
		})
	}
}

func TestFishSpeechMissingKey(t *testing.T) {
	capture := &fishUpstreamCapture{}
	newFishUpstream(t, capture)
	t.Setenv(fishSpeechKeyEnv, "")
	t.Setenv(fishSpeechKeyFileEnv, filepath.Join(t.TempDir(), "missing.env"))
	t.Setenv("HOME", t.TempDir())
	handler, _ := newSpeechRoutingTestHandlers(t, &speechCaptureExecutor{})
	resp := performSpeechRoutingRequest(t, "/v1/audio/speech", `{"model":"s3-pro-free","input":"hello"}`, handler.AudioSpeech)
	if resp.Code != http.StatusServiceUnavailable {
		t.Fatalf("status = %d, want 503: %s", resp.Code, resp.Body.String())
	}
	if capture.calls != 0 {
		t.Fatalf("upstream called without key")
	}
}

func TestFishSpeechUpstreamErrorPropagated(t *testing.T) {
	capture := &fishUpstreamCapture{status: http.StatusPaymentRequired, resp: []byte(`{"status":402,"message":"Insufficient API credit"}`), ctype: "application/json"}
	newFishUpstream(t, capture)
	setFishKeyFile(t, "FISH_AUDIO_API_KEY=test-fish-key\n")
	handler, _ := newSpeechRoutingTestHandlers(t, &speechCaptureExecutor{})
	resp := performSpeechRoutingRequest(t, "/v1/audio/speech", `{"model":"s3-pro-free","input":"hello"}`, handler.AudioSpeech)
	if resp.Code != http.StatusPaymentRequired {
		t.Fatalf("status = %d, want 402: %s", resp.Code, resp.Body.String())
	}
	if !strings.Contains(resp.Body.String(), "Insufficient API credit") {
		t.Fatalf("body = %s", resp.Body.String())
	}
}

func TestFishSpeechOpenAIVoiceNotSentAsReference(t *testing.T) {
	payload, format, err := buildFishSpeechPayload([]byte(`{"model":"s3-pro-free","input":"hi","voice":"alloy"}`))
	if err != nil {
		t.Fatal(err)
	}
	if format != "mp3" || strings.Contains(string(payload), "reference_id") {
		t.Fatalf("payload = %s format=%s", payload, format)
	}
}

func TestFishSpeechModelClassification(t *testing.T) {
	cases := []struct {
		model string
		free  bool
		fish  bool
	}{
		{"s3-pro-free", true, true},
		{"S2.1-Pro-Free", true, true},
		{"fish/s3-pro-free", true, true},
		{"s1", false, true},
		{"grok-tts", false, false},
		{"tts-1", false, false},
		{"", false, false},
	}
	for _, tc := range cases {
		if got := isFishSpeechFreeModel(tc.model); got != tc.free {
			t.Errorf("isFishSpeechFreeModel(%q) = %v, want %v", tc.model, got, tc.free)
		}
		if got := looksLikeFishSpeechModel(tc.model); got != tc.fish {
			t.Errorf("looksLikeFishSpeechModel(%q) = %v, want %v", tc.model, got, tc.fish)
		}
	}
}

func TestLoadFishSpeechKeysFromFile(t *testing.T) {
	t.Setenv(fishSpeechKeyEnv, "")
	t.Setenv(fishSpeechKeysEnv, "")
	setFishKeyFile(t, "# comment\nFISH_AUDIO_API_KEY=key-one\nFISH_AUDIO_API_KEYS=key-one,key-two\n")
	got := loadFishSpeechKeys()
	if len(got) != 2 || got[0] != "key-one" || got[1] != "key-two" {
		t.Fatalf("keys = %v", got)
	}
	if loadFishSpeechKey() != "key-one" {
		t.Fatalf("single key = %q", loadFishSpeechKey())
	}
}

func TestLoadFishSpeechKeysFromEnv(t *testing.T) {
	t.Setenv(fishSpeechKeyEnv, "env-primary")
	t.Setenv(fishSpeechKeysEnv, "env-primary,env-secondary")
	t.Setenv(fishSpeechKeyFileEnv, filepath.Join(t.TempDir(), "ignored.env"))
	got := loadFishSpeechKeys()
	if len(got) != 2 || got[0] != "env-primary" || got[1] != "env-secondary" {
		t.Fatalf("keys = %v", got)
	}
}

func TestLoadFishSpeechKeyBackwardCompat(t *testing.T) {
	t.Setenv(fishSpeechKeysEnv, "")
	t.Setenv(fishSpeechKeyEnv, "")
	setFishKeyFile(t, "export FISH_AUDIO_API_KEY=\"legacy-key\"\n")
	got := loadFishSpeechKeys()
	if len(got) != 1 || got[0] != "legacy-key" {
		t.Fatalf("keys = %v", got)
	}
}

func TestFishSpeechRoundRobinKeys(t *testing.T) {
	resetFishSpeechKeyCounter()
	capture := &fishUpstreamCapture{resp: []byte("ID3fishaudio"), ctype: "audio/mpeg"}
	newFishUpstream(t, capture)
	setFishKeyFile(t, "FISH_AUDIO_API_KEY=key-a\nFISH_AUDIO_API_KEYS=key-a,key-b\n")
	handler, _ := newSpeechRoutingTestHandlers(t, &speechCaptureExecutor{})
	indexes := make([]string, 0, 3)
	for i := 0; i < 3; i++ {
		resp := performSpeechRoutingRequest(t, "/v1/audio/speech", `{"model":"s3-pro-free","input":"hi"}`, handler.AudioSpeech)
		if resp.Code != http.StatusOK {
			t.Fatalf("request %d status = %d: %s", i, resp.Code, resp.Body.String())
		}
		indexes = append(indexes, resp.Header().Get("X-HG-TTS-Key-Index"))
	}
	if capture.calls != 3 {
		t.Fatalf("calls = %d", capture.calls)
	}
	wantAuths := []string{"Bearer key-a", "Bearer key-b", "Bearer key-a"}
	wantIdx := []string{"0", "1", "0"}
	for i := range wantAuths {
		if capture.auths[i] != wantAuths[i] || indexes[i] != wantIdx[i] {
			t.Fatalf("call %d auth=%q index=%q, want %q / %q", i, capture.auths[i], indexes[i], wantAuths[i], wantIdx[i])
		}
	}
}

func TestFishSpeechFailoverToNextKey(t *testing.T) {
	resetFishSpeechKeyCounter()
	capture := &fishUpstreamCapture{
		statusSeq: []int{http.StatusTooManyRequests, http.StatusOK},
		respSeq:   [][]byte{[]byte(`{"message":"rate limited"}`), []byte("ID3fishaudio")},
		ctype:     "audio/mpeg",
	}
	newFishUpstream(t, capture)
	setFishKeyFile(t, "FISH_AUDIO_API_KEY=key-a\nFISH_AUDIO_API_KEYS=key-a,key-b\n")
	handler, _ := newSpeechRoutingTestHandlers(t, &speechCaptureExecutor{})
	resp := performSpeechRoutingRequest(t, "/v1/audio/speech", `{"model":"s3-pro-free","input":"hi"}`, handler.AudioSpeech)
	if resp.Code != http.StatusOK {
		t.Fatalf("status = %d: %s", resp.Code, resp.Body.String())
	}
	if capture.calls != 2 {
		t.Fatalf("calls = %d, want 2", capture.calls)
	}
	if capture.auths[0] != "Bearer key-a" || capture.auths[1] != "Bearer key-b" {
		t.Fatalf("auths = %v", capture.auths)
	}
	if got := resp.Header().Get("X-HG-TTS-Key-Index"); got != "1" {
		t.Fatalf("used index = %q, want 1", got)
	}
	if resp.Body.String() != "ID3fishaudio" {
		t.Fatalf("body = %q", resp.Body.String())
	}
}

func TestFishSpeechNoFailoverOnClientError(t *testing.T) {
	resetFishSpeechKeyCounter()
	capture := &fishUpstreamCapture{status: http.StatusBadRequest, resp: []byte(`{"message":"bad input"}`)}
	newFishUpstream(t, capture)
	setFishKeyFile(t, "FISH_AUDIO_API_KEY=key-a\nFISH_AUDIO_API_KEYS=key-a,key-b\n")
	handler, _ := newSpeechRoutingTestHandlers(t, &speechCaptureExecutor{})
	resp := performSpeechRoutingRequest(t, "/v1/audio/speech", `{"model":"s3-pro-free","input":"hi"}`, handler.AudioSpeech)
	if resp.Code != http.StatusBadRequest {
		t.Fatalf("status = %d, want 400: %s", resp.Code, resp.Body.String())
	}
	if capture.calls != 1 {
		t.Fatalf("calls = %d, want 1 (no failover on 400)", capture.calls)
	}
}

func TestFishSpeechFailoverExhausted(t *testing.T) {
	resetFishSpeechKeyCounter()
	capture := &fishUpstreamCapture{
		statusSeq: []int{http.StatusUnauthorized, http.StatusPaymentRequired},
		respSeq:   [][]byte{[]byte(`{"message":"bad key"}`), []byte(`{"message":"no credit"}`)},
	}
	newFishUpstream(t, capture)
	setFishKeyFile(t, "FISH_AUDIO_API_KEY=key-a\nFISH_AUDIO_API_KEYS=key-a,key-b\n")
	handler, _ := newSpeechRoutingTestHandlers(t, &speechCaptureExecutor{})
	resp := performSpeechRoutingRequest(t, "/v1/audio/speech", `{"model":"s3-pro-free","input":"hi"}`, handler.AudioSpeech)
	if resp.Code != http.StatusPaymentRequired {
		t.Fatalf("status = %d, want 402: %s", resp.Code, resp.Body.String())
	}
	if capture.calls != 2 {
		t.Fatalf("calls = %d, want 2", capture.calls)
	}
	if got := resp.Header().Get("X-HG-TTS-Key-Index"); got != "1" {
		t.Fatalf("used index = %q, want 1", got)
	}
}


func TestFishSpeechForwardsStabilityParamsAndFullPoolFailover(t *testing.T) {
	resetFishSpeechKeyCounter()
	capture := &fishUpstreamCapture{
		statusSeq: []int{http.StatusTooManyRequests, http.StatusPaymentRequired, http.StatusOK},
		respSeq:   [][]byte{[]byte(`{"message":"rate limited"}`), []byte(`{"message":"no credit"}`), []byte("ID3fishaudio")},
		ctype:     "audio/mpeg",
	}
	newFishUpstream(t, capture)
	setFishKeyFile(t, "FISH_AUDIO_API_KEYS=key-a,key-b,key-c\n")
	handler, _ := newSpeechRoutingTestHandlers(t, &speechCaptureExecutor{})
	resp := performSpeechRoutingRequest(
		t,
		"/v1/audio/speech",
		`{"model":"s3-pro-free","input":"長い物語","reference_id":"v1","temperature":0.45,"top_p":0.7,"chunk_length":300,"condition_on_previous_chunks":true,"normalize":true,"language":"ja","latency":"balanced"}`,
		handler.AudioSpeech,
	)
	if resp.Code != http.StatusOK {
		t.Fatalf("status = %d: %s", resp.Code, resp.Body.String())
	}
	if capture.calls != 3 {
		t.Fatalf("calls = %d, want 3 across full key pool", capture.calls)
	}
	if capture.auths[2] != "Bearer key-c" {
		t.Fatalf("auths = %v", capture.auths)
	}
	if capture.body["temperature"] != 0.45 || capture.body["top_p"] != 0.7 || capture.body["chunk_length"] != float64(300) {
		t.Fatalf("stability params not forwarded: %v", capture.body)
	}
	if capture.body["condition_on_previous_chunks"] != true || capture.body["normalize"] != true {
		t.Fatalf("boolean params not forwarded: %v", capture.body)
	}
	if capture.body["language"] != "ja" || capture.body["latency"] != "balanced" {
		t.Fatalf("language/latency not forwarded: %v", capture.body)
	}
}

func TestFishSpeechIgnoresInvalidLanguageAndLatency(t *testing.T) {
	resetFishSpeechKeyCounter()
	capture := &fishUpstreamCapture{status: http.StatusOK, resp: []byte("ID3ok"), ctype: "audio/mpeg"}
	newFishUpstream(t, capture)
	setFishKeyFile(t, "FISH_AUDIO_API_KEY=key-a\n")
	handler, _ := newSpeechRoutingTestHandlers(t, &speechCaptureExecutor{})
	resp := performSpeechRoutingRequest(
		t,
		"/v1/audio/speech",
		`{"model":"s3-pro-free","input":"テスト","language":"auto","latency":"turbo"}`,
		handler.AudioSpeech,
	)
	if resp.Code != http.StatusOK {
		t.Fatalf("status = %d: %s", resp.Code, resp.Body.String())
	}
	if _, ok := capture.body["language"]; ok {
		t.Fatalf("auto language should be omitted: %v", capture.body)
	}
	if _, ok := capture.body["latency"]; ok {
		t.Fatalf("invalid latency should be omitted: %v", capture.body)
	}
}
