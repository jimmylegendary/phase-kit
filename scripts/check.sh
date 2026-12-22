#!/bin/bash
# phase-kit full validation gate — exits 0 only when failed, errors, skipped, xfailed, and xpassed are all 0.

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." 2>/dev/null && pwd)"
if [ -z "$ROOT" ] || ! cd "$ROOT"; then
  echo "check failed: could not change directory to repository root"
  exit 1
fi

if ! command -v node >/dev/null 2>&1 || ! node --version >/dev/null 2>&1; then
  echo "check failed: node is not available on PATH"
  exit 1
fi
if [ ! -x .venv/bin/python ]; then
  echo "check failed: .venv/bin/python not found"
  exit 1
fi

TESTS_DIR="${PK_CHECK_TESTS:-tests}"
OUT="$(mktemp)"
trap 'rm -f "$OUT"' EXIT

PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="$ROOT" .venv/bin/python -m pytest -p no:cacheprovider -q -rA "$TESTS_DIR" >"$OUT" 2>&1
RC=$?
cat "$OUT"

SECTION="$(awk '/^=+ short test summary info =+$/ { on = 1; next } on { print }' "$OUT")"
count_lines() {
  printf '%s\n' "$SECTION" | grep -c -E "^$1 "
}
PASSED="$(count_lines PASSED)"
FAILED="$(count_lines FAILED)"
ERRORS="$(count_lines ERROR)"
SKIPPED="$(count_lines SKIPPED)"
XFAILED="$(count_lines XFAIL)"
XPASSED="$(count_lines XPASS)"

REASONS=""
[ "$RC" -ne 0 ] && REASONS="$REASONS pytest exit code $RC;"
[ "$FAILED" -gt 0 ] && REASONS="$REASONS failed=${FAILED};"
[ "$ERRORS" -gt 0 ] && REASONS="$REASONS errors=${ERRORS};"
[ "$SKIPPED" -gt 0 ] && REASONS="$REASONS skipped=${SKIPPED};"
[ "$XFAILED" -gt 0 ] && REASONS="$REASONS xfailed=${XFAILED};"
[ "$XPASSED" -gt 0 ] && REASONS="$REASONS xpassed=${XPASSED};"
[ "$PASSED" -eq 0 ] && REASONS="$REASONS passed=0;"

if [ -n "$REASONS" ]; then
  echo "check failed:$REASONS"
  echo "check summary: passed $PASSED | failed $((FAILED + ERRORS)) (skipped $SKIPPED | xfailed $XFAILED | xpassed $XPASSED) -> FAIL"
  exit 1
fi
echo "check summary: passed $PASSED | failed 0 (skipped 0 | xfailed 0 | xpassed 0) -> PASS"
exit 0
