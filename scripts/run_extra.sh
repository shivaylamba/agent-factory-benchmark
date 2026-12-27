#!/usr/bin/env bash
# Runs that follow scripts/run_all.sh: the alternate Builder, then A3 with a 10K prefix (three repeats, same seeds as
# the main matrix). Pass the PID of a running run_all.sh to wait for it first. Safe to repeat: finished runs are skipped.
cd "$(dirname "$0")/.."
opts=(--record)
attempt() {
  for pause in 60 300 900 0; do
    .venv/bin/cnf "$@" "${opts[@]}"
    code=$?
    [ $code -eq 0 ] && return 0
    [ $code -eq 3 ] && echo "GIVING UP, stopped on budget: $*" && exit 3
    [ $pause -gt 0 ] && sleep $pause
  done
  echo "GIVING UP on: $*"
  return 1
}
if [ -n "$1" ]; then while kill -0 "$1" 2>/dev/null; do sleep 15; done; fi
attempt run --arch A3 --builder-model zai-org/GLM-5.3-Flash --tag altbuilder
attempt matrix --config bench/config.small-prefix.yaml --arch A3 --tag smallprefix
echo "EXTRA DONE"
