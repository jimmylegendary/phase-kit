#!/bin/bash
# phase-kit 전체 시험 게이트 — 실패·오류·skip·xfail·xpass가 모두 0건이어야 exit 0.

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." 2>/dev/null && pwd)"
if [ -z "$ROOT" ] || ! cd "$ROOT"; then
  echo "check 실패: 저장소 루트로 이동하지 못했습니다"
  exit 1
fi

if ! command -v node >/dev/null 2>&1 || ! node --version >/dev/null 2>&1; then
  echo "check 실패: node가 PATH에 없습니다"
  exit 1
fi
if [ ! -x .venv/bin/python ]; then
  echo "check 실패: .venv/bin/python이 없습니다"
  exit 1
fi

TESTS_DIR="${PK_CHECK_TESTS:-tests}"
OUT="$(mktemp)"
trap 'rm -f "$OUT"' EXIT

PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="$ROOT" .venv/bin/python -m pytest -q -rA "$TESTS_DIR" >"$OUT" 2>&1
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
[ "$RC" -ne 0 ] && REASONS="$REASONS pytest 종료 코드 $RC;"
[ "$FAILED" -gt 0 ] && REASONS="$REASONS 실패 ${FAILED}건;"
[ "$ERRORS" -gt 0 ] && REASONS="$REASONS 오류 ${ERRORS}건;"
[ "$SKIPPED" -gt 0 ] && REASONS="$REASONS skipped ${SKIPPED}건;"
[ "$XFAILED" -gt 0 ] && REASONS="$REASONS xfailed ${XFAILED}건;"
[ "$XPASSED" -gt 0 ] && REASONS="$REASONS xpassed ${XPASSED}건;"
[ "$PASSED" -eq 0 ] && REASONS="$REASONS 통과한 시험이 0건;"

if [ -n "$REASONS" ]; then
  echo "check 실패:$REASONS"
  echo "check 요약: 통과 $PASSED · 실패 $((FAILED + ERRORS)) (skipped $SKIPPED · xfailed $XFAILED · xpassed $XPASSED) → 실패"
  exit 1
fi
echo "check 요약: 통과 $PASSED · 실패 0 (skipped 0 · xfailed 0 · xpassed 0) → 통과"
exit 0
