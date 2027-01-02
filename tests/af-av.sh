#!/usr/bin/env bash
# af-av: unittest suite for the distributable checker, then init --base
# delivery of the skill, command, script, and templates.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
TMP="$(mktemp -d)"
trap 'rm -rf "${TMP}"' EXIT
export PYTHONDONTWRITEBYTECODE=1

(cd "${ROOT}/tests/af_av" && python3 -m unittest discover -q)

TARGET="${TMP}/target"
mkdir -p "${TARGET}"
git -C "${TARGET}" init -q
"${ROOT}/scripts/init.sh" "${TARGET}" --base >/dev/null

fail=0
for rel in \
  .cursor/skills/af-av/SKILL.md \
  .cursor/skills/af-av/scripts/af_av_check.py \
  .cursor/skills/af-av/templates/af.md \
  .cursor/skills/af-av/templates/av.md \
  .cursor/commands/af-av.md \
  .cursor/skills/slice/SKILL.md \
  .cursor/commands/slice.md \
  .cursor/rules/roadmap-progress.mdc \
  docs/DECISIONS.md; do
  if [[ ! -f "${TARGET}/${rel}" ]]; then
    echo "FAIL: missing ${rel}" >&2
    fail=1
  fi
done

if ! grep -q "Critical-gate" "${TARGET}/.cursor/skills/af-av/scripts/af_av_check.py"; then
  echo "FAIL: checker does not report Critical-gate" >&2
  fail=1
fi
if grep -q "Blocks-on-conflict" "${TARGET}/.cursor/skills/af-av/scripts/af_av_check.py"; then
  echo "FAIL: checker still prints Blocks-on-conflict" >&2
  fail=1
fi
if ! grep -q "transitive" "${TARGET}/.cursor/rules/roadmap-progress.mdc"; then
  echo "FAIL: decision gate does not describe transitive impact" >&2
  fail=1
fi

if [[ "${fail}" -ne 0 ]]; then
  exit 1
fi
echo "OK: af-av suite and init --base delivery"
