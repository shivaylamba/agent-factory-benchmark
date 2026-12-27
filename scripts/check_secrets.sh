#!/usr/bin/env bash
# Fail if a tracked or staged file, or any commit, contains something shaped like a Nebius key or bearer token.
set -euo pipefail
pattern='v1\.C[A-Za-z0-9_-]{40,}|[Bb]earer [A-Za-z0-9._-]{40,}'
if git grep -nIE "$pattern" -- . || git diff --cached | grep -nE "$pattern"; then echo "possible secret in the tree" >&2; exit 1; fi
if git log -p --all | grep -qE "$pattern"; then echo "possible secret in history" >&2; exit 1; fi
echo "no secrets found"
