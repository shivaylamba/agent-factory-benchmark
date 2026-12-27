#!/usr/bin/env bash
# Follow-up runs, added after the main results were known: A5 (large-context Boss) and A6 (parallel Builders, no Boss), three
# each with the seeds of the main matrix and in alternating order, then A3 with a 300K prefix once.
# Safe to repeat: finished runs are skipped and a run that was cut off continues. Stops at the first run that reaches its spending limit.
cd "$(dirname "$0")/.."
attempt() {
  for pause in 60 300 900 0; do
    .venv/bin/cnf run "$@" --resume --record
    code=$?
    [ $code -eq 0 ] && return 0
    [ $code -eq 3 ] && echo "GIVING UP, stopped on budget: $*" && exit 3
    [ $pause -gt 0 ] && sleep $pause
  done
  echo "GIVING UP on: $*"
  exit 1
}
a5() { attempt --config bench/config.big-boss.yaml --arch A5 --seed "$1" --tag followup --max-usd 35; }
a6() { attempt --arch A6 --seed "$1" --tag followup --max-usd 5; }
a5 101; a6 101
a6 202; a5 202
a5 303; a6 303
attempt --config bench/config.300k-prefix.yaml --arch A3 --seed 101 --tag largeprefix --max-usd 15
echo "FOLLOW-UP DONE"
