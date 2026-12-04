#!/usr/bin/env bash
# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
#
# Checks of this solution that need no AWS access: required files, license headers, secrets, account ids,
# dangerous patterns and Python syntax. With --tests it also runs the Python unit tests.
# Usage: scripts/validate.sh [--tests]
# A missing core file fails the run. A missing community file (contribution guide, code of conduct, security policy, issue and
# pull request templates) only prints a warning, because a copy of this solution inside a larger repository keeps them at the
# root of that repository.
set -u
cd "$(dirname "$0")/.." || exit 2
fail=0
ok()   { printf '  ok    %s\n' "$1"; }
bad()  { printf '  FAIL  %s\n' "$1"; fail=1; }
warn() { printf '  warn  %s\n' "$1"; }

list_files() {
  if git rev-parse --is-inside-work-tree >/dev/null 2>&1; then
    git ls-files
  else
    find . -type f -not -path './.git/*' -not -path '*/node_modules/*' -not -path '*/cdk.out/*' -not -path '*/build/*' | sed 's|^\./||'
  fi
}
FILES=$(list_files)
is_text() { case "$1" in *.png|*.jpg|*.svg|*.ico|*.woff|*.woff2|*.zip|package-lock.json|*THIRD-PARTY-LICENSES) return 1;; *) return 0;; esac; }

echo "Required files"
for f in README.md NOTICE THIRD-PARTY-LICENSES .gitignore \
         requirements.txt pyproject.toml .env.example .cfnlintrc \
         docs/SECURITY_SCAN_JUSTIFICATION.md \
         docs/ARCHITECTURE.md docs/IMPLEMENTATION_GUIDE.md docs/COST_ESTIMATE.md docs/SECURITY_SCOPE.md docs/PERMISSIONS.md \
         docs/MODELS.md docs/ORGANIZATIONS.md docs/WORKLOADS.md \
         docs/images/architecture.png docs/images/accounts-and-organizations.png docs/images/scan-and-audit-flow.png \
         docs/images/diagrams/architecture.py docs/images/diagrams/accounts_and_organizations.py docs/images/diagrams/scan_and_audit_flow.py \
         docs/images/diagrams/README.md \
         spoke/service-quota-agent-spoke.template.yaml spoke/service-quota-agent-org-onboarding.template.yaml; do
  if [ -e "$f" ]; then ok "$f"; else bad "missing $f"; fi
done

echo "Community files (optional: a warning when missing)"
for f in CONTRIBUTING.md CODE_OF_CONDUCT.md SECURITY.md .github/PULL_REQUEST_TEMPLATE.md .github/ISSUE_TEMPLATE/bug_report.md; do
  if [ -e "$f" ]; then ok "$f"; else warn "missing $f (optional)"; fi
done

echo "License headers (SPDX MIT-0 in the first lines of source files)"
missing=0
while IFS= read -r f; do
  case "$f" in
    *.py|*.ts|*.tsx|*.js|*.mjs|*.sh) ;;
    *) continue;;
  esac
  case "$f" in */node_modules/*|*/cdk.out/*|*/build/*) continue;; esac
  if ! head -12 "$f" | grep -q 'SPDX-License-Identifier: MIT-0'; then bad "no MIT-0 header: $f"; missing=1; fi
done <<< "$FILES"
[ "$missing" -eq 0 ] && ok "every .py, .ts, .tsx, .js, .mjs and .sh file carries the header"

echo "Secrets and keys"
hits=$(while IFS= read -r f; do is_text "$f" && [ -f "$f" ] && grep -HnE 'AKIA[0-9A-Z]{16}|aws_secret_access_key[[:space:]]*[=:][[:space:]]*["'"'"']?[A-Za-z0-9/+=]{40}|-----BEGIN [A-Z ]*PRIVATE KEY-----|xox[abp]-[0-9A-Za-z-]{10,}|ghp_[0-9A-Za-z]{36}' "$f"; done <<< "$FILES" | grep -v 'IOSFODNN7EXAMPLE\|bPxRfiCYEXAMPLEKEY')
if [ -z "$hits" ]; then ok "no access keys, private keys or tokens"; else echo "$hits" | head -20; bad "possible secrets above"; fi

echo "Account ids (only obvious placeholders are allowed)"
hits=$(FILES="$FILES" python3 - <<'PY'
import os
import re

fake = {"123456789012", "987654321098", "210987654321", "234567890123", "012345678901"}


def placeholder(digits):
    if digits in fake or len(set(digits)) == 1 or re.fullmatch(r"[1-9]0{11}", digits) or re.search(r"([0-9])\1{7}", digits):
        return True
    blocks = [digits[i:i + 4] for i in range(0, 12, 4)]
    return all(len(set(block)) == 1 for block in blocks) or len(set(blocks)) == 1


for name in os.environ["FILES"].splitlines():
    if not name or name.endswith(("package-lock.json", "THIRD-PARTY-LICENSES", ".png")):
        continue
    try:
        with open(name, encoding="utf-8") as handle:
            lines = handle.read().splitlines()
    except (OSError, UnicodeDecodeError):
        continue
    for number, line in enumerate(lines, 1):
        for match in re.finditer(r"(?<![0-9])([0-9]{12})(?![0-9])", line):
            if not placeholder(match.group(1)):
                print(f"{name}:{number}: {match.group(1)}")
PY
)
if [ -z "$hits" ]; then ok "no real-looking 12-digit account ids"; else echo "$hits" | head -20; bad "account ids above"; fi

echo "Dangerous patterns in Python source (tests excluded)"
hits=$(grep -RnE '(^|[^A-Za-z_.])(eval|exec)\(|os\.system\(|shell=True|pickle\.loads?\(|yaml\.load\(' --include='*.py' source scripts 2>/dev/null | grep -vE '/tests?/|/test_')
if [ -z "$hits" ]; then ok "no eval, exec, os.system, shell=True, pickle or unsafe yaml"; else echo "$hits" | head -20; bad "patterns above"; fi

echo "Python syntax"
if python3 -m compileall -q source/lambda scripts >/dev/null 2>&1; then ok "compileall"; else bad "a Python file does not compile"; fi

if [ "${1:-}" = "--tests" ]; then
  echo "Unit tests"
  if python3 -m pytest -q -p no:cacheprovider source/lambda/services/quotaIntelligenceAgent scripts/tests; then ok "pytest"; else bad "pytest failed"; fi
fi

if [ "$fail" -eq 0 ]; then echo "validate.sh: all checks passed"; else echo "validate.sh: FAILED"; fi
exit "$fail"
