#!/usr/bin/env bash
# loop-run.sh -- one 15-minute cycle: regression, live run (if creds), report, journal.
# Intended for a systemd timer from git, not crontab.
set -u
cd "$(dirname "$0")/.."

STAMP="$(date -u +%Y-%m-%dT%H:%MZ)"
REPORT="loop/LOOP_REPORT.md"
STATE="loop/state.json"

echo "[$STAMP] cycle start"

if ! bash loop/regression-check.sh; then
  echo "- $STAMP виток: REGRESS FAIL — мутации остановлены, нужен разбор" >> loop/LOOP_STATE.md
  exit 1
fi

VERDICT="CLEAN"
LIVE="skipped"
if [ -n "${TG_API_ID:-}" ] && [ -n "${TG_API_HASH:-}" ] && [ -f "${TG_SESSION:-/nonexistent}" ]; then
  LIVE="ran"
  if python3 runner/ub_runner.py --all >/tmp/ub-run.out 2>&1; then
    VERDICT="PASS"
  else
    VERDICT="FAIL"
  fi
else
  echo "  SKIP  live run: TG_API_ID/TG_API_HASH/TG_SESSION not set"
fi

{
  echo ""
  echo "## Виток $STAMP"
  echo ""
  echo "- Регресс: CLEAN"
  echo "- Живой прогон: $LIVE → $VERDICT"
  [ -f /tmp/ub-run.out ] && echo "- Вывод: \`/tmp/ub-run.out\`"
  echo ""
} >> "$REPORT"

echo "- $STAMP виток: регресс CLEAN, живой прогон $LIVE → $VERDICT" >> loop/LOOP_STATE.md
echo "[$STAMP] cycle done: $VERDICT"
[ "$VERDICT" = "FAIL" ] && exit 1
exit 0
