#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
go test ./internal/runtime/executor -run '^(TestHachimi|TestAntigravityBuildRequest|TestAntigravityExecuteStreamReusesUpstreamConnection|TestAntigravityStreamSynthesizesOpenAIToolCallsFinishReason|TestApplyClaudeHeaders)' -count=1
go test ./internal/auth/codex ./internal/auth/kimi ./internal/buildinfo -count=1
go test ./internal/config -run 'SignInWithChatGPT|SIWC' -count=1
go test ./internal/runtime/executor/helps -run 'XAI.*Version|FetchXAI' -count=1
