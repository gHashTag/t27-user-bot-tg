#!/usr/bin/env bash
# regression-check.sh -- first step of every loop cycle.
# No paid calls, no network. Exit 0 only when every check passes.
set -u
cd "$(dirname "$0")/.."

FAIL=0
ok()   { printf '  OK    %s\n' "$1"; }
fail() { printf '  FAIL  %s\n' "$1"; FAIL=1; }

echo "--- repo layout ---"
for p in specs/userbot_dispatcher.t27 runner/ub_runner.py runner/scenarios.json loop/SKILL.md; do
  [ -f "$p" ] && ok "$p" || fail "missing $p"
done

echo "--- spec parses ---"
T27C=""
for c in /Users/playom/.trios-host-a/tools/t27c /Users/playom/t27/target/release/t27c "$(command -v t27c 2>/dev/null || true)"; do
  [ -n "$c" ] && [ -x "$c" ] && T27C="$c" && break
done
if [ -n "$T27C" ]; then
  if "$T27C" parse specs/userbot_dispatcher.t27 >/dev/null 2>&1; then
    ok "t27c parse specs/userbot_dispatcher.t27"
  else
    fail "t27c parse specs/userbot_dispatcher.t27"
  fi
  if "$T27C" test-report specs/userbot_dispatcher.t27 >/dev/null 2>&1; then
    ok "t27c test-report specs/userbot_dispatcher.t27"
  else
    fail "t27c test-report specs/userbot_dispatcher.t27"
  fi
else
  printf '  SKIP  t27c not found\n'
fi

echo "--- scenarios.json ---"
if python3 -c 'import json,sys; json.load(open("runner/scenarios.json"))' 2>/dev/null; then
  ok "runner/scenarios.json is valid JSON"
else
  fail "runner/scenarios.json is not valid JSON"
fi

echo "--- python syntax ---"
if python3 -m py_compile runner/ub_runner.py 2>/dev/null; then
  ok "runner/ub_runner.py compiles"
else
  fail "runner/ub_runner.py does not compile"
fi

echo "--- secrets in tracked files ---"
if git ls-files | grep -Eq '\.session$|^\.env$|/\.env$'; then
  fail "a session or .env file is tracked by git"
else
  ok "no .session / .env tracked"
fi
if git grep -nE 'TG_API_HASH=[^[:space:]]+|api_hash["'"'"']?\s*[:=]\s*["'"'"'][0-9a-f]{20,}' -- ':!*.example' ':!loop/regression-check.sh' ':!*.md' >/dev/null 2>&1; then
  fail "possible api_hash value in tracked files"
else
  ok "no api_hash values in tracked files"
fi

echo "--- loop state ---"
for p in loop/LOOP_STATE.md loop/state.json; do
  [ -f "$p" ] && ok "$p" || fail "missing $p"
done
python3 -c 'import json; json.load(open("loop/state.json"))' 2>/dev/null && ok "loop/state.json is valid JSON" || fail "loop/state.json is not valid JSON"

echo
if [ "$FAIL" -ne 0 ]; then
  echo "REGRESS FAIL"
  exit 1
fi
echo "REGRESS CLEAN"
exit 0
