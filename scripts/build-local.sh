#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
mkdir -p bin
revision=$(git rev-parse --short HEAD)
if ! git diff --quiet || ! git diff --cached --quiet || [ -n "$(git ls-files --others --exclude-standard)" ]; then
  revision="$revision-dirty"
fi
core_version=$(git tag --merged HEAD --list 'v[0-9]*.[0-9]*.[0-9]*' --sort=-v:refname | head -n 1 | sed 's/^v//')
if [ -z "$core_version" ]; then
  core_version="dev"
fi
built_at=$(date -u +%Y-%m-%dT%H:%M:%SZ)
go build -trimpath -ldflags "-X main.Version=$core_version -X main.Commit=$revision -X main.BuildDate=$built_at" -o bin/hachimi-gateway ./cmd/server
shasum -a 256 bin/hachimi-gateway
