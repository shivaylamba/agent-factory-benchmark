#!/usr/bin/env bash
# The full experiment plan, in order of importance. Safe to interrupt: finished runs are skipped on the next start.
cd "$(dirname "$0")/.."
opts=(--record)
attempt() { # a failed run stops the command; try again a few times, because finished runs are kept
  for pause in 60 300 900 0; do
    .venv/bin/cnf "$@" "${opts[@]}"
    code=$?
    [ $code -eq 0 ] && return 0
    [ $code -eq 3 ] && echo "GIVING UP, stopped on budget: $*" && exit 3 # never retry: it would spend the same again
    [ $pause -gt 0 ] && sleep $pause
  done
  echo "GIVING UP on: $*"
  return 1
}
attempt matrix || exit 1
# These runs share a prefix with the one before, so wait before each one to give them similar starts. The cache does
# not always lapse in that time; the warm-up calls in each ledger show how a run started.
cooldown=${COOLDOWN_S:-3600}
for builders in 1 2 8; do sleep "$cooldown"; attempt run --arch A3 --builders $builders --tag sweep; done
sleep "$cooldown"
attempt run --arch A3 --boss moonshotai/Kimi-K3.1-Pro --tag boss
echo "ALL DONE"
