# Security scan justification

This document records the automated security scans that were run on the Multi-Account Quota Agent sample before publication,
what each scan reported, and why each finding is either a real issue to fix or acceptable in this sample. It is written
for an external security reviewer. The scan results of sections 3 to 6 come from runs on 2026-11-18 on a copy of the
exported tree of version 1.1.0 before the project got its published name and its new file names, and from the runs of Bandit,
Semgrep and detect-secrets that were repeated on 2026-11-19 on a copy of the tree with the new file names and on 2026-11-24
on a copy of the tree that is published, with the same results; section 2 summarizes them. The license review (section 7) and
the repolinter run (section 9) are results of 2026-10-09 on the tree of version 1.0.0 (an internal version that was not
published), the last runs of those tools; the summary marks them. Section 13 lists which checks were run for version 1.1.0
and which were not; where something was not run, this is stated in the section "What was not part of this scan".

Multi-Account Quota Agent is sample code, not a hardened product. The sections "Residual risks and hardening" and the linked documents
`docs/ISOLATION.md` and `docs/AUDIT.md` state the limits of what it protects.

## 1. Scope and tools

The scans of 2026-11-18 ran on a copy of the exported tree of version 1.1.0 (567 files) before the project got its
published name and its new file names, made without the version-control directory, installed dependencies or build output.
Nothing was installed in the copy: npm audit read the lock files (`--package-lock-only`), pip-audit resolved the
requirement files itself, and the other scanners read the files of the tree. Environment: Python 3.13.7, Node.js
v24.8.0, npm 11.6.0. These runs are dated 2026-11-18 (all dates in this document are UTC). On 2026-11-19, Bandit, Semgrep (the same packs) and detect-secrets
were run again, with the same versions and commands, on a copy of the tree with the new file names (567 files) and
gave the same findings, counts and locations under the new file names. On 2026-11-24 the same runs were repeated on
a copy of the tree that is published (566 files: the folder has no `LICENSE` file of its own, and the project has
its published name) and gave the same findings, counts and locations; the Semgrep runs over the whole copy read one
file fewer (564 instead of 565, and 401 instead of 402 with the default ignore list), the `LICENSE` file. The
published `docs/bandit_scan_results.txt` is the output of the run of 2026-11-24. pip-audit, npm audit, cfn-lint,
`cdk synth` and the Jest suite with cdk-nag were not run again for this document. The rename changed no dependency
and no version: the lock files differ from the scanned ones only in the name of the project's own package and in a
shortened deprecation note of old `glob` versions (three entries), the `package.json` files only in that name and,
in two of them, the description, and the requirement and constraints files are unchanged. The checks of the rename
on 2026-11-19, made on the renamed development tree and not for this document, passed the Jest suite with the
cdk-nag test (13 suites, 288 tests, as before), `cdk synth` wrote a cdk-nag report of the main stack with the same
95 compliant and 52 suppressed rows, and cfn-lint reported nothing on the two spoke templates and the synthesized
templates. This document uses the file and resource names after the rename. The copy held the two scan documents of
an earlier run (`docs/SECURITY_SCAN_JUSTIFICATION.md` and `docs/bandit_scan_results.txt`); the secrets scan and the
text search of section 6 were repeated on a copy that holds the documents as they are published.

| Scanner | Version | Command (run from the root of the solution, the folder that holds `package.json`, unless stated) | Targets |
|---|---|---|---|
| Bandit | 1.9.4 | `bandit -r source/lambda/services/quotaIntelligenceAgent/src scripts -f txt -o bandit_scan_results.txt`; a second run with `-ll` (medium severity and above) and one with `-f json` were used for counting; a run with `--ignore-nosec -f json` shows what the `nosec` markers hide (section 3) | The Python files of the Lambda source and of the `scripts` directory including `scripts/tests` (152 files, 22,629 lines of code) |
| Semgrep, four packs | 1.180.0 | `semgrep scan --config p/javascript --config p/typescript --config p/python --config p/secrets --metrics off --no-git-ignore --json -o semgrep.json source/resources/lib source/lambda/services/quotaIntelligenceAgent/src frontend/src` | 301 files (15 in `source/resources/lib`, 110 in the Lambda source, 176 in `frontend/src`); rule packs fetched from the public Semgrep registry at run time; the packs of the run of 2026-10-09 |
| Semgrep, broader packs | 1.180.0 | `semgrep scan --config p/default --metrics off --no-git-ignore --timeout 60 --json -o FILE .`, and the same with `p/security-audit` and with `p/owasp-top-ten`, each in its own run over the whole copy; the copy holds an empty `.semgrepignore` file, which switches off the default ignore list of Semgrep (it skips `tests` folders); a run of all seven packs together (the same flags, `--timeout 60` included), with and without `--disable-nosem`, shows what the `nosemgrep` markers hide (section 4) | 565 files of the copy |
| detect-secrets | 1.5.0 | `detect-secrets scan --all-files --exclude-files '(^\|/)package-lock\.json$'` (the backslash before the pipe only escapes the table cell); a second run with `--disable-filter detect_secrets.filters.allowlist.is_line_allowlisted` shows what the `pragma: allowlist secret` markers hide (section 6) | Every file of the tree except the npm lock files |
| pip-audit | 2.10.1 | `pip-audit -r FILE -f json` (full dependency resolution) for the three requirements files; `pip-audit -r FILE --no-deps --disable-pip -f json` for the already-pinned bundling constraints, and for the constraints file of version 1.0.0 as a comparison | `requirements.txt` at the root; `requirements.txt` and `requirements-dev.txt` in `source/lambda/services/quotaIntelligenceAgent`; `source/resources/bundling/constraints.txt` |
| npm audit | npm 11.6.0 | `npm audit --package-lock-only --omit=dev --json` and `npm audit --package-lock-only --json`, each in its own directory | The lock files of the copy: root, `source/resources` and `frontend` |
| cfn-lint | 1.39.1 | `cfn-lint spoke/service-quota-agent-spoke.template.yaml spoke/service-quota-agent-org-onboarding.template.yaml` (the command of the README) on the copy; `cfn-lint FILE` on each of the two templates that `cdk synth` writes (see below) | The two spoke templates of the copy; the synthesized hub template `service-quota-agent.template.json` and the synthesized spoke demo template `service-quota-agent-spoke-demo.template.json` |

The hub template and the spoke demo template are not files of the exported tree: `cdk synth` writes them. They were
synthesized on the development tree that the copy was exported from, on 2026-11-18. The console had been built before
(`npm run build` in `frontend`), because the hub stack reads and deploys the built console. `cdk synth` ran in
`source/resources` once for the hub and once with
`-c deploySpokeDemo=true -c spokeExternalId=<32 hexadecimal characters>` for the demo spoke, with the AWS credential
variables unset. The Python bundling of the agent downloaded the pinned packages from the package index while it ran.
The build output and the synthesized templates were removed after the lint run.

The license and repository-health tools below were last run on 2026-10-09, on the tree of version 1.0.0 (section 13):

| Tool | Version | Command | Targets |
|---|---|---|---|
| pip-licenses | 5.5.5 | `pip-licenses --format=markdown --order=license`, pointed at isolated virtual environments with `requirements.txt` and `requirements-dev.txt` installed | Python dependencies |
| license-checker | 25.0.1 | `npx license-checker --summary`, `--json` and `--production` in each npm directory | npm dependencies |
| repolinter | 0.12.0 | `npx repolinter lint DIRECTORY` with the default ruleset, on a copy without installed npm packages | Repository community files and headers |

Version 1.1.0 changed the source code after the scans of 2026-10-09, so the results of sections 3 to 6 are new results
for the tree of version 1.1.0 and not a copy of the earlier ones. The three npm lock files and the `package.json` files
list the same dependencies at the same versions as in version 1.0.0 (the build of this document compares them with the
files of version 1.0.0 without the version number and the name of the package itself, and without the description in the
`package.json` files), and so do the published `requirements-dev.txt` and the root `requirements.txt` (the build
compares their `==` pins with those of version 1.0.0). The published `requirements-dev.txt` already pinned its versions
in version 1.0.0; only the copy that was scanned on 2026-10-09, before publication, had open lower bounds (Appendix B).
The Python pins of the Lambda bundle were raised after those first scans: the agent `requirements.txt` and
`constraints.txt` pin strands-agents 1.48.0 (1.42.0 before), `constraints.txt` pins certifi 2026.10.18 (2026.7.22
before), opentelemetry-api and opentelemetry-sdk 1.45.2 (1.45.1 before), and opentelemetry-instrumentation,
opentelemetry-instrumentation-threading and opentelemetry-semantic-conventions 0.66b2 (0.66b1 before). pip-audit on the
constraints file of version 1.0.0, run on 2026-11-18 for this comparison, reports 6 advisory records in 3 packages
(certifi 2026.7.22, fixed in 2026.10.18, opentelemetry-api 1.45.1, fixed in 1.45.2 and strands-agents 1.42.0, fixed in
1.43.0 and 1.48.0); the current pins reach the fixed version of each.

## 2. Summary

Severity columns follow each tool's own scale. For npm audit "High" includes critical advisories. pip-audit and
detect-secrets do not report severity.

| Scanner | High | Medium | Low | Disposition |
|---|---|---|---|---|
| Bandit (Lambda source and scripts) | 0 | 0 | 958 | No exploitable issue. No result has medium or high severity. Of the 958 low findings, 955 are test assertions and 3 are deliberate best-effort exception handlers. A further 15 results (14 low, 1 medium) carry a reviewed `nosec` marker and are not counted in these columns; section 3 lists them and judges each. |
| Semgrep (JavaScript, TypeScript, Python, secrets packs) | 0 | 0 | 0 | 0 findings from 261 rules on 301 files. |
| Semgrep (p/default, p/security-audit, p/owasp-top-ten) | 1 error | 1 | 16 warning | p/default reports 18 findings, p/security-audit 3 and p/owasp-top-ten 1, in 17 distinct places; all of them are in p/default. None is an exploitable issue; section 4.2 gives a verdict for each. |
| detect-secrets | n/a | n/a | n/a | 13 hits in 9 files, all test data, documentation example values or public test vectors, or lines of tests that the Bandit report quotes. No real secret. A further 14 hits in 8 files carry a `pragma: allowlist secret` marker and are not counted; section 6 lists them. |
| pip-audit, shipped set (agent `requirements.txt`, bundling `constraints.txt`) | 0 | 0 | 0 | No known vulnerabilities in 49 and 50 packages respectively. |
| pip-audit, agent `requirements-dev.txt` | 0 | 0 | 0 | No known vulnerabilities in 64 packages. |
| pip-audit, root `requirements.txt` | 0 | 0 | 0 | No known vulnerabilities in 71 packages. |
| npm audit, root, production | 0 | 0 | 0 | No vulnerabilities. |
| npm audit, root, including development dependencies | 4 | 6 | 0 | Two advisories, in `minimatch` and `picomatch`, reached through the TypeScript ESLint packages of the lint toolchain; development dependencies only. The audit names a fix without a major change. |
| npm audit, `source/resources` with `--omit=dev` | 0 | 0 | 0 | Every dependency of the CDK app is a development dependency. |
| npm audit, `source/resources` including development dependencies | 39 | 3 | 0 | Build and test tooling on the deployer's machine; not deployed. For `aws-cdk-lib` npm names a fix without a major change (2.277.0); for the three Jest packages (`jest`, `ts-jest`, `@types/jest`) it names only version 26.6.3 for `jest`, version 26.5.6 for `ts-jest` and version 28.1.8 for `@types/jest`, each flagged as a major change and each a downgrade from the installed version. |
| npm audit, `frontend` (production and all are identical) | 86 (2 critical, 84 high) | 8 | 3 | All reached only through `react-scripts` build tooling; none is a dependency of the packages the browser application imports. For `react-scripts` itself the only remedy that the report names is a downgrade to version 0.0.0. |
| cfn-lint (the two spoke templates, the synthesized hub template and the synthesized spoke demo template) | 0 | 0 | 0 | No findings (cfn-lint 1.39.1). |
| Licenses (pip-licenses, license-checker; last run on 2026-10-09) | n/a | n/a | n/a | No GPL-only or other strong-copyleft license was found in any dependency. Items outside the approved list (MPL-2.0 packages, one compound license, OR-combinations) are listed in section 7. |
| repolinter (default ruleset; last run on 2026-10-09) | n/a | n/a | n/a | 12 rules pass, 3 fail (no support file, no CI configuration, no contact address in the code of conduct; a contact address was added afterwards). |

## 3. Bandit findings

Bandit reported 958 issues: by severity Low 958, Medium 0, High 0; by confidence High 958, Medium 0, Low 0. Two rule ids
fired: B101 and B110. Only 3 of the 958 issues are in the Lambda source; the other 955 are in `scripts/tests`. The full
raw output of this run is in `docs/bandit_scan_results.txt`.

Bandit skipped 15 further results because the line carries a `# nosec` marker with a rule id. It lists them as
"potential issues skipped due to specifically being disabled" and reports 0 "lines skipped (#nosec)", because the
markers name rule ids. A second run with `--ignore-nosec` does not honour the markers and reports 973 issues (Low 972,
Medium 1, High 0): the difference to the first run is exactly the 15 marked results, which are the second table below
and are judged in this section. Each marker gives its reason on the same line, except the one on the call of the Slack
post helper, whose reason is the comment above the call. Bandit prints a warning for each word of such a reason that it
reads as a rule id (65 lines "Test in comment" in the log of the run); the markers take effect all the same, which the
second run shows. With `-ll` (medium and above) the first run reports no issue.

Four of the six results in the Lambda source (the three B110 and the B105 in `audit/redact.py`) are at the same files
and lines as in the scan of 2026-10-09 (which reported 247 issues in 11,055 lines of code). The B310 in
`plugins/builtin/slack_notifier.py` is the same finding, moved from line 39 to line 44, and the B107 in
`tools/list_accounts.py` is new with version 1.1.0. The count has grown with the tree: the scanned code grew from 11,055
to 22,629 lines of code because version 1.1.0 added Lambda modules, verification scripts and tests.

Results in the first run (not marked):

| Rule | Location | Severity / confidence (CWE) | Verdict | Argument |
|---|---|---|---|---|
| B110 try/except/pass | `source/lambda/services/quotaIntelligenceAgent/src/lambda_handler.py:30` | Low / High (CWE-703) | Acceptable, by design | See below. |
| B110 try/except/pass | `source/lambda/services/quotaIntelligenceAgent/src/observability/metrics.py:36` | Low / High (CWE-703) | Acceptable, by design | See below. |
| B110 try/except/pass | `source/lambda/services/quotaIntelligenceAgent/src/tools/correlate_events.py:155` | Low / High (CWE-703) | Acceptable; optional tidy-up | See below. |
| B101 assert used (955 hits) | 21 files of `scripts/tests` | Low / High (CWE-703) | Acceptable, test code | See below. |

Results that carry a `nosec` marker (shown by the run with `--ignore-nosec`, skipped by the first run):

| Rule | Location | Severity / confidence (CWE) | Verdict | Argument |
|---|---|---|---|---|
| B310 urllib urlopen | `source/lambda/services/quotaIntelligenceAgent/src/plugins/builtin/slack_notifier.py:44` | Medium / High (CWE-22) | False positive; closed in code and marked | See below. |
| B105 hardcoded password string | `source/lambda/services/quotaIntelligenceAgent/src/audit/redact.py:20` | Low / Medium (CWE-259) | False positive, marked | See below. |
| B107 hardcoded password default | `source/lambda/services/quotaIntelligenceAgent/src/tools/list_accounts.py:30` | Low / Medium (CWE-259) | False positive, marked | See below. |
| B105 hardcoded password string (3 hits) | `scripts/tests/test_framework.py:89`, `scripts/tests/test_r2_checks.py:1015`, `scripts/tests/test_r2_checks.py:1024` | Low / Medium (CWE-259) | False positive, marked | See below. |
| B404, B603, B607 process start (9 hits) | `scripts/tests/test_doc_claims_match_code.py` (2); `scripts/tests/test_doc_claims_mutations.py` (2); `scripts/tests/test_doc_tests_on_a_model_tree.py` (2); `scripts/tests/test_validate_sh.py` (3) | Low / High (CWE-78) | Acceptable, test code, marked | See below. |

**B310, `slack_notifier.py:44`.** The flagged line is:

```text
        with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310  # nosec B310  # nosemgrep: python.lang.security.audit.dynamic-urllib-use-detected.dynamic-urllib-use-detected
```

The rule warns that `urlopen` accepts `file:` and custom schemes. The helper `post_json` refuses such a URL before it
builds the request (lines 37 to 39 of the same file):

```text
    parsed = urlparse(target)
    if parsed.scheme != 'https' or not parsed.hostname:  # urlparse lower-cases the scheme
        raise urllib.error.URLError('only https URLs are allowed')
```

The plug-in also checks the host before it calls the helper. `_webhook_url()` accepts only an https URL on one of the
two Slack hosts (lines 134 to 136 of the same file):

```text
        parsed = urlparse(url)
        if parsed.scheme != 'https' or parsed.hostname not in ALLOWED_WEBHOOK_HOSTS:
            raise ValueError(f'webhook parameter is not an https URL on {" or ".join(ALLOWED_WEBHOOK_HOSTS)}')
```

with `ALLOWED_WEBHOOK_HOSTS = ('hooks.slack.com', 'hooks.slack-gov.com')`. `notify()` calls `_webhook_url()` first and returns without
sending if it raises. The URL is read from an operator-managed secure parameter, not from request data, so no caller of the API can
influence it. Tests in `source/lambda/services/quotaIntelligenceAgent/tests/unit/plugins/test_notifiers.py` feed an `http://` URL, a
foreign host, a look-alike host (`hooks.slack.com.evil.example.com`) and a non-URL to the plug-in
(`test_slack_rejects_webhooks_outside_slack`), and call `post_json` itself with other schemes
(`test_post_json_refuses_anything_but_https_before_any_request`); each is rejected and no request is sent. The call line carries
`# nosec B310` and `# nosemgrep: ...dynamic-urllib-use-detected`, so the finding is closed in code and marked as reviewed. The host
allow list is applied in `_webhook_url()` only, not repeated inside `post_json`.

**B110, `lambda_handler.py:30`.** The code is:

```text
except Exception:  # noqa: BLE001 - opentelemetry is optional
    pass
```

It wraps a compatibility patch for an optional telemetry library at import time. If the patch cannot be applied the
library keeps its default behaviour. The module logger is created later in the file, so there is nothing to log with at
this point. No security decision depends on this block.

**B110, `observability/metrics.py:36`.** The code is:

```text
    except Exception:  # noqa: BLE001 - see docstring
        pass
```

The docstring of `emit_metric` states "Never raises: telemetry must not fail a request." The function prints one
metrics line; a failure to build or print it loses one data point and must not turn a user request into an error.

**B110, `tools/correlate_events.py:155`.** The code is:

```text
                    except Exception:
                        pass
```

inside a `try` that parses one CloudTrail event record and sets `is_auto`, which defaults to `False` just before. A
malformed record is still counted and listed; it is only classed as "not automated". The tool is read-only analysis.
Optional tidy-up: narrow the handler to `(ValueError, TypeError, AttributeError)`.

**B105, `audit/redact.py:20`.** The flagged line is:

```text
_KEYED_SECRET_NAMES = r'(?:aws[_-]?secret[_-]?access[_-]?key|secret[_-]?access[_-]?key|secret[_-]?key|client[_-]?secret|api[_-]?key|access[_-]?token|auth[_-]?token|token|secret)'  # nosec B105 - key-name pattern, not a credential
```

The variable name contains "SECRET" and the value is a string, which is what the rule looks for. The value is a regular
expression fragment that lists the key names the redactor must scrub from audit text; it is not a credential. The line is marked
`# nosec B105` with that reason.

**B107, `tools/list_accounts.py:30`.** The flagged text is the parameter list of the chat tool `list_accounts`:

```text
def list_accounts(q: str = '', organization: str = '', ou: str = '', status: str = '', limit: int = DEFAULT_LIMIT,  # nosec B107 - paging cursor, empty means first page
                  next_token: str = '') -> str:
```

The rule flags a function parameter whose name contains "token" and whose default is a string. Here `next_token` is the
paging cursor of the account list ("the next_token of the previous answer, to continue", says the docstring) and the
default is the empty string, which means the first page. The cursor encodes the alias and the account id of the last row
of the previous page; it is a position in a list and not a credential, because the list holds only the accounts that the
caller may use whatever the cursor says. A cursor that does not decode is refused with the error code
`invalid_next_token`. The line is marked `# nosec B107` with that reason.

**B105, `scripts/tests/test_framework.py:89`.** The flagged line is:

```text
    assert report["summary"] == {"pass": 1, "fail": 0, "skip": 1, "pending": 1, "total": 3, "ok": True}  # nosec B105 - test value, not a credential
```

The string "pass" is the name of the counter for passed checks in the verification report. It is a test expectation, not
a password. The line is marked `# nosec B105` with the reason "test value, not a credential".

**B105, `scripts/tests/test_r2_checks.py:1015` and `:1024`.** Both flagged lines use the dictionary key `next_token`
with the value "abc": one line is part of the reply of a fake accounts route, the other asserts the paging cursor that
the check sent. The value is a stand-in for a paging cursor in a test, not a credential. Both lines are marked
`# nosec B105` with the reason "dummy paging cursor in a test".

**B404, B603 and B607, test helpers.** These 9 results (B404 4, B603 4, B607 1) are in four test files:
`test_doc_claims_match_code.py` (2), `test_doc_claims_mutations.py` (2), `test_doc_tests_on_a_model_tree.py` (2) and
`test_validate_sh.py` (3). B404 flags `import subprocess`; B603 flags a call to `subprocess.run`; B607 flags a call that
names the program without a path. The calls start two programs with a fixed list of arguments and no shell: the Python
interpreter (`sys.executable`), to run `pytest` on a test file or on a model copy of the tree, or the verification
script in list mode, and `bash`, to run `scripts/validate.sh` on a copy of the tree. `bash` is found by name. The
arguments are fixed strings and paths inside the solution folder or a temporary folder, and none of them comes from a
user or from the network. This code runs only when the tests run and is not part of the deployed function. Every line is
marked with the reason "fixed list, no shell" (and `# nosemgrep` for the Semgrep rule `dangerous-subprocess-use-audit`).
Two more test files outside the Bandit targets (`tests/unit/test_bundle_layout.py` and
`tests/unit/test_dynamodb_rules.py` in the Lambda tests folder) start the Python interpreter the same way and carry the
same markers.

**B101, `scripts/tests/`.** All 955 hits are `assert` statements in the 21 test files and test helpers of
`scripts/tests/`, for example `assert report["stack"] == "s" and len(report["checks"]) == 3`
(`scripts/tests/test_framework.py:90`). pytest relies on plain assertions. The rule exists because assertions are
removed when Python runs with `-O`, which matters for runtime checks and not for tests. No B101 finding is in the Lambda
source under `src`.

No other Bandit test fired. The default checks for `eval` and `exec`, unsafe deserialization, weak hashes, disabled TLS
verification, binding to all interfaces and calls with `shell=True` reported nothing in any of the 152 files.

**Review markers in the tree.** The tree carries four kinds of inline markers. The counts are taken from the files of the tree
(without the two scan documents, which quote marked lines):

| Marker | Lines | Files | What it marks | Effect |
|---|---|---|---|---|
| `# nosec B...` | 30 | 18 | Bandit rules (number of lines): B105 (14), B106 (2), B107 (1), B310 (1), B404 (6), B603 (6), B607 (1). Each line gives its reason: a name pattern that is not a credential, a dummy paging cursor, a documentation example key, a fixed argument list without a shell. | Bandit skips the named rule on that line. 14 of the lines are in files that Bandit scans in this section (the Lambda source and `scripts`); the other 16 are in the Lambda tests folder, which the Bandit command of section 1 does not read. |
| `# nosemgrep: RULE` | 7 | 7 | `dangerous-subprocess-use-audit` (6, test helpers that start a process with a fixed list), `dynamic-urllib-use-detected` (1, the Slack post helper) | Semgrep skips the rule on that line. A run of all seven packs with `--disable-nosem` reports 1 more finding than the run without that flag: the Slack helper (section 4.2). |
| `# pragma: allowlist secret` | 23 | 10 | detect-secrets: the AWS documentation example keys (16 lines), dummy values and dummy token replies in tests (6) and the placeholder account id of `scripts/tests/test_cli.py` (1) | detect-secrets skips the line; the hits that this hides are listed in section 6. |
| `# gitleaks:allow` | 17 | 8 | The same example keys (16 lines) and the documentation placeholder account id `111122223333` in `scripts/tests/test_cli.py` (1) | Only for gitleaks. gitleaks is not part of the scans of this document and was not run; the markers are placed for it. |

## 4. Semgrep

### 4.1 The four packs of the earlier scans

Semgrep 1.180.0 loaded 271 rules from the four registry packs and ran 261 of them on 301 files (multi-language 36 rules
on 301 files, JavaScript 68 on 175, Python 151 on 109, TypeScript 74 on 15). It reported 0 findings, 0 blocking findings
and 0 errors, and parsed essentially 100 percent of the lines. Semgrep was started with `--metrics off`. The rules come
from a public registry and can change; a later run may report different results. The scan of 2026-10-09 covered 195
files and also reported no finding. This run reads the three directories named in section 1 and is the same run as
before, for comparison. It says nothing about packs that were not run.

### 4.2 The broader packs

Three further packs of the public registry, `p/default`, `p/security-audit` and `p/owasp-top-ten`, were run each in its
own run over the whole copy of the export. A first run without the empty `.semgrepignore` file read 402 files and
skipped 32 paths (files and folders) by Semgrep's default ignore list: the Python files of `scripts/tests` and the
Lambda tests folder; its results are not used. The runs below read the whole copy, tests included.

| Pack | Rules run | Files | Findings | Error | Medium | Warning | Parse errors |
|---|---|---|---|---|---|---|---|
| p/default | 509 | 565 | 18 | 1 | 1 | 16 | 1 |
| p/security-audit | 107 | 565 | 3 | 1 | 0 | 2 | 0 |
| p/owasp-top-ten | 255 | 565 | 1 | 0 | 1 | 0 | 1 |

The parse error in p/default and in p/owasp-top-ten is the same: Semgrep parses part of `scripts/validate.sh` (line 26
and line 53) incompletely; the file is read otherwise. The three runs report 17 distinct places (p/default reports one
place, `source/resources/__tests__/cross-layer.test.ts:25`, twice); every finding of p/security-audit and of
p/owasp-top-ten is also in p/default. None of them is a vulnerability of the code that runs in the account. The verdict
for each place:

| Rule | Location | Severity | Packs | Verdict | Argument |
|---|---|---|---|---|---|
| detect-child-process | `source/resources/lib/python-bundling.ts:27` | Error | p/default, p/security-audit | Acceptable | `runWithSpawn` calls `spawnSync(command, args, ...)` without a shell. Its one caller, `LocalPythonBundling.tryBundle`, passes the Python interpreter (`SERVICE_QUOTA_AGENT_PYTHON` of the deployer's own environment, default `python3`) and a fixed list of pip arguments with the paths of the bundle; no request or user data reaches it. It runs on the deployer's machine when the CDK app is synthesized. |
| npm-missing-minimum-release-age | `.npmrc:1` | Medium | p/default, p/owasp-top-ten | Hardening suggestion, not applied | The rule asks for a minimum age of newly published package versions. The `.npmrc` of the solution sets only `fund=false`. The three lock files pin every version with an integrity hash (section 6). Not a vulnerability. |
| detect-non-literal-regexp | `source/resources/__tests__/cross-layer.test.ts:76` | Warning | p/default | Acceptable, test code | A test builds a regular expression from the name of a metric that the test itself lists; it reads the Python files of the solution. |
| missing-integrity | `frontend/public/index.html:13` | Warning | p/default | False positive | The flagged `link` element is the page icon and its address is a `data:` URI inside the file; the page loads no script or style sheet from another host. |
| non-literal-import | `source/lambda/services/quotaIntelligenceAgent/src/api/deps.py:117` | Warning | p/default | Acceptable | `importlib.import_module(package)` runs over the fixed tuple `('accounts', 'workloads')` to clear their caches in tests. |
| non-literal-import | `source/lambda/services/quotaIntelligenceAgent/src/plugins/registry.py:211` | Warning | p/default | Acceptable | A plug-in written as `module:<package.module>:<ClassName>` in the `QS_PLUGINS` setting of the deployment is imported after the module path and the class name match a strict identifier pattern; the setting is an environment variable of the Lambda function, set by the operator, not request data. |
| non-literal-import | `source/lambda/services/quotaIntelligenceAgent/src/plugins/registry.py:215` | Warning | p/default | Acceptable | A built-in plug-in id is imported only when it is one of the fixed names in `BUILTIN_IDS` and matches the identifier pattern. |
| non-literal-import | `source/lambda/services/quotaIntelligenceAgent/tests/conftest.py:42` | Warning | p/default | Acceptable, test code | A test import hook that maps `src.<module>` to `<module>`; the names are the ones the interpreter asks for. |
| non-literal-import | `source/resources/bundling/src-alias/__init__.py:27` | Warning | p/default | Acceptable | The same import alias in the Lambda bundle: `src.<module>` is mapped to the bare module name that the interpreter asks for; it needs no outside input. |
| path-join-resolve-traversal | `source/resources/__tests__/cross-layer.test.ts:25` | Warning | p/default | Acceptable, test code | A test that walks the Python files of the solution. |
| path-join-resolve-traversal | `source/resources/__tests__/python-bundling.test.ts:13` | Warning | p/default | Acceptable, test code | A test helper that makes a temporary folder. |
| path-join-resolve-traversal | `source/resources/__tests__/service-catalog.test.ts:12` | Warning | p/default | Acceptable, test code | A test helper that writes a temporary file. |
| path-join-resolve-traversal | `source/resources/lib/frontend-hosting.construct.ts:27` | Warning | p/default | Acceptable | `path.join(buildDir, "index.html")` with the build folder of the console, a path of the deployer's machine during synthesis. |
| path-join-resolve-traversal | `source/resources/lib/python-bundling.ts:86` | Warning | p/default | Acceptable | `path.join` with the fixed source folder of the agent and the literal `src`, at synthesis time. |
| path-join-resolve-traversal | `source/resources/lib/python-bundling.ts:88` | Warning | p/default | Acceptable | `path.join` with the bundle output folder and the literal `src`, at synthesis time. |
| unknown-value-with-script-tag | `source/resources/__tests__/hub-template.ts:20` | Warning | p/default, p/security-audit | Acceptable, test code | A test fixture writes a small `index.html` with an inline script to a temporary folder, to test how the content security policy hashes inline scripts. |
| unknown-value-with-script-tag | `source/resources/__tests__/service-quota-agent.stack.test.ts:28` | Warning | p/default, p/security-audit | Acceptable, test code | The same kind of fixture in the stack test. |

A run of all seven packs together (the four of section 4.1 and these three) over the same copy reports 18 findings, and
19 with `--disable-nosem`. The one finding that the `nosemgrep` markers hide is the `dynamic-urllib-use-detected`
warning in the Slack post helper (section 3, B310). The six `nosemgrep` markers on the subprocess calls of the tests
mark a rule, `dangerous-subprocess-use-audit`, that none of the seven packs contains: with the markers switched off the
run reports nothing on those lines. All runs of this section allow 60 seconds for a rule on a file (`--timeout 60`);
Semgrep stops a rule after 5 seconds by default and reports a timeout as an error. None of the runs below reports a
timeout. The partial parse of `scripts/validate.sh` is the only error of the runs below.

## 5. Dependency audit

### 5.1 Python (pip-audit 2.10.1)

| File | Method | Packages audited | Result |
|---|---|---|---|
| `source/lambda/services/quotaIntelligenceAgent/requirements.txt` (runtime; pins strands-agents 1.48.0, boto3 1.43.109, numpy 2.5.3, slack-bolt 1.30.0, slack-sdk 3.45.0) | pip resolves the transitive set | 49 | No known vulnerabilities |
| `source/resources/bundling/constraints.txt` (the exact versions pinned into the Lambda bundle, among them strands-agents 1.48.0, certifi 2026.10.18 and the OpenTelemetry packages 1.45.2 and 0.66b2) | already pinned, no resolution | 50 | No known vulnerabilities |
| `source/lambda/services/quotaIntelligenceAgent/requirements-dev.txt` (the runtime pins plus the test tools moto, pytest and three pytest plug-ins) | pip resolves | 64 | No known vulnerabilities |
| `requirements.txt` at the root (the runtime pins plus the same test tools, `requests` and `cfn-lint`) | pip resolves | 71 | No known vulnerabilities |
| `source/resources/bundling/constraints.txt` of version 1.0.0 (a comparison, not part of the tree) | already pinned, no resolution | 50 | 6 advisory records in 3 packages: certifi 2026.7.22, fixed in 2026.10.18, opentelemetry-api 1.45.1, fixed in 1.45.2 and strands-agents 1.42.0, fixed in 1.43.0 and 1.48.0 |

The Lambda bundle is built from the agent's `requirements.txt` with `constraints.txt` as a constraints file
(`source/resources/lib/python-bundling.ts`). The direct dependencies are pinned in the requirement files and the whole
set that goes into the bundle is pinned in `constraints.txt`, which pip-audit audited as pinned. The pins that the
comparison row names were raised in version 1.1.0; the current pins are at or above the fixed version that the
advisories name. The other files pin only their direct packages, so pip-audit resolved their transitive packages on
2026-11-18 and a later install can resolve newer versions: the resolved set of the agent's `requirements.txt` differs
from the pinned bundle in 14 packages (anyio, botocore, certifi, click, pycparser, pydantic, pydantic-core,
pydantic-settings, python-multipart, s3transfer, sse-starlette, starlette, typing-inspection and wrapt) and the pinned
set holds `packaging`, which pip did not resolve. Both sets have no known vulnerabilities, and pip-audit reported no
package that it had to skip. All audit results are valid for the date of the run.

### 5.2 npm (npm audit)

npm audit read the lock files of the copy (`--package-lock-only`) and asked the registry for advisory data on
2026-11-18. The three lock files list the same packages at the same versions as in version 1.0.0, and the counts differ
from the earlier scans of this tree (2026-10-09 to 2026-10-16: no vulnerable package at the root, 38 vulnerable packages
in `source/resources` and 111 vulnerable packages in `frontend`). The version of npm is the same, 11.6.0, and the lock
files list the same packages at the same versions (the scanned files differ from the earlier ones at most in the version
number of the project's own package, and the published files also in its name, which the rename changed, and in a
shortened deprecation note of old `glob` versions), so the advisory data that npm fetches at run time is the input
that can differ; this document did not establish what changed in the advisory data. Because the data can change, a
later run can give other counts again.

**Root** (`package.json`: ESLint, Prettier, TypeScript and the TypeScript ESLint plug-in, all development dependencies).
Production audit: 0 vulnerabilities. Full audit: 10 vulnerable packages in 110 (6 moderate, 4 high, 0 critical), from
two advisories, one in `minimatch` ("minimatch has potential denial of service via globparts amplification"; CWE-405)
and one in `picomatch` ("picomatch vulnerable to ReDoS through single-branch repeated extglobs"; CWE-1333). They are
`typescript-eslint` 8.71.1, which is the direct dependency, the five `@typescript-eslint` packages below it, the copy of
`minimatch` that `@typescript-eslint/typescript-estree` carries, `picomatch` and the two packages that depend on it,
`fdir` and `tinyglobby`. It is lint tooling on the developer's machine and not part of anything deployed. The audit
names a fix without a major change for all ten; it was not applied (`npm audit fix` was not run).

**`source/resources` (the CDK application).** Every dependency is a development dependency (aws-cdk-lib, cdk-nag,
constructs, jest, ts-jest, ts-node, typescript, aws-cdk and type packages), so `npm audit --omit=dev` reports 0
vulnerabilities. The full audit reports 42 vulnerable packages (0 critical, 39 high, 3 moderate, 0 low), which come from
30 distinct advisories in eight packages. The four direct packages affected are aws-cdk-lib 2.233.0, jest 30.2.0,
ts-jest 29.4.6 and @types/jest 30.0.0 (the last three carry no advisory of their own); the other packages with an
advisory (brace-expansion, fast-uri, minimatch, picomatch, glob, ajv, yaml) are transitive. `jest`, `ts-jest`,
`@types/jest` and 31 more packages of the Jest toolchain are reported because they depend, directly or through other
packages, on `glob`, `minimatch` or `picomatch`; they carry no advisory of their own. npm names a fix without a major
change for aws-cdk-lib: version 2.277.0. For the three direct Jest packages it names only version 26.6.3 for `jest`,
version 26.5.6 for `ts-jest` and version 28.1.8 for `@types/jest`; it flags each as a major change, and each is a
downgrade from the installed version (30.2.0, 29.4.6 and 30.0.0, in the same order), so none is a usable fix. The Jest
suite was not run against another version of any of these packages.

| Severity | Package and installed version | Issue | CWE | Exploitable here? |
|---|---|---|---|---|
| High (2), low (1) | aws-cdk-lib 2.233.0 | OS command injection in `NodejsFunction` bundling and in its Docker bundling; CodeBuild S3 log encryption boolean inversion | CWE-78, 311, 682 | No. The CDK app does not use `NodejsFunction` or CodeBuild; a search of `source/resources/lib` and `source/resources/bin` found no use. The Lambda is bundled from Python. |
| High (5), moderate (2) | brace-expansion 1.1.12 | Denial of service (exponential or unbounded expansion, deep recursion, hang) | CWE-400, 407, 674, 770 | No. Build and test tooling on the deployer's machine; no remote user input reaches it. |
| High (8), moderate (2), low (2) | fast-uri 3.1.0 | Host confusion, request forgery, authority injection and path traversal when parsing crafted URIs | CWE-20, 22, 41, 116, 140, 172, 177, 178, 180, 436, 551, 918 | No. Bundled inside aws-cdk-lib; it runs on the deployer's machine when the CDK app is synthesized, not in the account. |
| High (3), moderate (1) | minimatch 3.1.2 and 9.0.9 | Regular-expression denial of service and denial of service through glob pattern amplification | CWE-405, 407, 1333 | No, same reason as brace-expansion. |
| High (1) | picomatch 4.0.7 and 2.3.2 | Regular-expression denial of service through repeated extglob patterns | CWE-1333 | No, same reason as brace-expansion. Also reached through the Jest packages that match file names. |
| Moderate (1) | glob 10.5.0 | Cancellation by an abort signal does not stop the file system walk after a timeout | CWE-400 | No. Reached through `jest`; test tooling on the deployer's machine. |
| Moderate (1) | ajv 8.17.1 | Regular-expression denial of service with the `$data` option | CWE-400, 1333 | No, tooling time only. |
| Moderate (1) | yaml 1.10.2 | Stack overflow on deeply nested YAML collections | CWE-674 | No, tooling time only. |

Several of these copies are bundled inside the `aws-cdk-lib` package (the lock file marks them as bundled), so updating
`aws-cdk-lib` is how they are replaced. None of these packages is part of the Lambda function bundle (built from the
Python requirements, see `source/resources/lib/python-bundling.ts`); they run on the deployer's machine when the CDK app
is synthesized or tested. Verdict: not exploitable in the sample; fix by raising the exact pin of `aws-cdk-lib` in
`source/resources/package.json`, regenerating `package-lock.json` and re-running the Jest suite; for `jest`, `ts-jest`
and `@types/jest` the audit offers only the downgrades named above, which were not applied and are not a usable remedy.
This is a recommended update before any production use, not a runtime vulnerability.

**`frontend` (React console).** `react-scripts` is listed under `dependencies`, and the package declares no
`devDependencies`, so `npm audit --omit=dev` and the full audit give the same result: 97 vulnerable packages (2
critical, 84 high, 8 moderate, 3 low) caused by 90 distinct advisories in 29 packages (2 critical, 45 high, 32 moderate,
11 low). The only direct dependency affected is `react-scripts` 5.0.1.

Whether the advisories can reach a browser: the application source imports only `react`, `react-dom`,
`@cloudscape-design/*`, `react-markdown` and `remark-gfm` (plus the Node built-ins `util` and `crypto`). The dependency
closure of those nine runtime packages, computed from `frontend/package-lock.json`, contains 150 of the 1,431 locked
packages, and none of the 29 packages with advisories is in it. Every affected package is therefore reachable only
through `react-scripts`, which provides the build, the development server and the test runner.

| Severity | Packages (installed version) | Nature of the issues | Exploitable in the deployed sample? |
|---|---|---|---|
| Critical (2) | proxy-addr 2.0.7 (spoofing through an IPv4-mapped IPv6 trust subnet; CWE-290, 348); shell-quote 1.8.4 (command injection in `quote()`; CWE-78) | Server and shell helper packages reached only through `react-scripts` | No. Neither is part of the browser application or the deployed system. They could matter only on a developer machine, for example if the local development server is exposed to an untrusted network or untrusted files are fed to the build tooling. |
| High (45) | body-parser, brace-expansion 1.1.15 and 2.1.1, browserslist, compression, fast-uri 3.1.2, follow-redirects, form-data, js-yaml 4.2.0 and 3.14.2, launch-editor, nanoid, node-forge 1.4.0, nth-check, picomatch, postcss 8.5.15 and 7.0.39, serialize-javascript, shell-quote, source-map-js, svgo 2.8.2 and 1.3.2, underscore, webpack-dev-middleware | Denial of service and regular-expression complexity; URI parsing, host confusion and request forgery (fast-uri); cryptographic and TLS library issues (node-forge); credential headers on redirects (follow-redirects); path traversal and file read in source-map and development-server handling (postcss, webpack-dev-middleware); script-removal gaps in SVG optimisation (svgo); code injection through `RegExp.flags` (serialize-javascript) | No. These run at build or test time on the repository's own sources, or in the local development server. |
| Moderate (32) | node-forge 1.4.0 (7), webpack-dev-server 4.15.2 (6), postcss 8.5.15 and 7.0.39 (3), qs 6.15.2 (3), fast-uri 3.1.2 (2), launch-editor 2.14.1 (2), baseline-browser-mapping, brace-expansion, colord, http-proxy-middleware, js-yaml, postcss-selector-parser, serialize-javascript, svgo, uuid | Development-server cross-origin and request-forgery issues, library issues in certificate, TLS and HTTP handling (node-forge), parser denial of service and quadratic complexity, buffer bounds check (uuid) | No, same reason. |
| Low (11) | node-forge 1.4.0 (6), fast-uri 3.1.2 (2), @tootallnate/once 1.1.2, body-parser 1.20.5, serialize-javascript 4.0.0 and 6.0.2 | Control-flow scoping; size-limit enforcement; path equivalence and scheme injection; certificate and padding checks; unescaped script end tag | No. |

Fix status: the fix that `npm audit` names for these packages depends on the run: the split differed between runs on the
same lock file. In the scan of this document, for 23 of the 97 packages the only remedy that the audit report names is
`react-scripts` version 0.0.0, flagged as a major change, which is a downgrade and not a usable fix. For the other 74
packages the report shows a fix without a major change; it was not applied, because `npm audit fix` changes the lock
file and was not run. Realistic remedies for the `react-scripts` advisories are per-package `overrides` in
`frontend/package.json` or replacing the build tool; neither was attempted because they change the build. Mitigation in
the meantime: build on a trusted machine and do not expose the development server (`npm start`) to untrusted networks.
The production build output is static files; none of the affected packages is part of the application's own dependency
closure.

## 6. Secrets scan (detect-secrets 1.5.0)

The scan covered all files of the tree except the npm lock files and reported 13 hits in 9 files (the scan of 2026-10-09
reported 11 hits in 6 files). All are in test or fixture files, except the two hits in the Bandit report, which quote
lines of the tests that Bandit flagged. None is a real secret.

| Location | Detector | Verdict | Reason |
|---|---|---|---|
| `docs/bandit_scan_results.txt:6907` | Hex High Entropy String | Scan document | The Bandit report quotes the lines of the tests that it flags; this is the line with the sequential hex literal `0123456789abcdef0123456789abcdef` of `scripts/tests/test_plan.py`. |
| `docs/bandit_scan_results.txt:7045` | Hex High Entropy String | Scan document | The Bandit report quotes the lines of the tests that it flags; this is the line with the short sequential hex literal of `scripts/tests/test_plan.py`. |
| `frontend/src/testing/auditFixtures.js:15` | Hex High Entropy String | Placeholder | `user_agent_hash` fixture value (32 hex characters) for UI tests. |
| `frontend/src/testing/auditFixtures.js:35` | Hex High Entropy String | Public test vector | `prompt_sha256` equals the SHA-256 of the empty string (verified with a hash library). |
| `frontend/src/testing/auditFixtures.js:37` | Hex High Entropy String | Public test vector | `response_sha256` equals the SHA-256 of the text "foo" (verified). |
| `scripts/tests/test_plan.py:110` | Hex High Entropy String | Placeholder | Sequential hex literal `0123456789abcdef0123456789abcdef` passed as a dry-run external id. |
| `scripts/tests/test_plan.py:148` | Hex High Entropy String | Placeholder | Short sequential hex literal passed as a dry-run external id of an organization. |
| `source/lambda/services/quotaIntelligenceAgent/tests/integration/test_r2_environment_offline.py:36` | Secret Keyword | Placeholder | The text of the default value of two optional settings in a table of expected environment variables: no value is set. |
| `source/lambda/services/quotaIntelligenceAgent/tests/unit/accounts/conftest.py:55` | Secret Keyword | Placeholder | Fake token-service reply: the secret access key and the session token are the words "secret" and "token". |
| `source/lambda/services/quotaIntelligenceAgent/tests/unit/accounts/test_selection.py:55` | Hex High Entropy String | Test input | Digit strings among the invalid account selectors that the selection parser must refuse. |
| `source/resources/__tests__/fixtures/spoke-demo-role-policy.json:17` | Hex High Entropy String | Placeholder | Sequential hex literal used as the external id in the fixture of the demo role policy. |
| `source/resources/__tests__/physical-names.test.ts:36` | Base64 High Entropy String | Test input | A parameter path with the documentation placeholder account id, used to compute the longest parameter name. |
| `source/resources/__tests__/quota-intelligence-agent.construct.test.ts:716` | Hex High Entropy String | Placeholder | The ten-character placeholder that the test substitutes for a reference it cannot resolve. |

Lines that carry the marker `# pragma: allowlist secret` are skipped by detect-secrets. A second run with the inline
allow-list filter switched off (`--disable-filter detect_secrets.filters.allowlist.is_line_allowlisted`) reports 14 more
hits in 8 files than the run above. They are the lines of the tests that feed the AWS documentation example keys, a
dummy token reply or dummy values to the redaction and masking code, which has to remove them. Each hit was checked
against the line; the ones that hold a value in the form of a secret are the documentation examples:

| Location | Detector | Verdict | Reason |
|---|---|---|---|
| `source/lambda/services/quotaIntelligenceAgent/tests/integration/test_response_masking_offline.py:18` | Base64 High Entropy String | Documentation example | The AWS documentation example secret key, used as input to the masking test, which checks that it is removed. |
| `source/lambda/services/quotaIntelligenceAgent/tests/integration/test_response_masking_offline.py:18` | Secret Keyword | Documentation example | The AWS documentation example secret key, used as input to the masking test, which checks that it is removed. |
| `source/lambda/services/quotaIntelligenceAgent/tests/integration/test_slack_reply_masking_offline.py:15` | Base64 High Entropy String | Documentation example | The AWS documentation example secret key, used as input to the masking test, which checks that it is removed. |
| `source/lambda/services/quotaIntelligenceAgent/tests/integration/test_slack_reply_masking_offline.py:15` | Secret Keyword | Documentation example | The AWS documentation example secret key, used as input to the masking test, which checks that it is removed. |
| `source/lambda/services/quotaIntelligenceAgent/tests/unit/accounts/test_org_discovery.py:328` | Secret Keyword | Placeholder | The same fake token-service reply as in `conftest.py`: the words "secret" and "token". |
| `source/lambda/services/quotaIntelligenceAgent/tests/unit/audit/test_redact.py:28` | Base64 High Entropy String | Documentation example | The AWS documentation example secret key, used as input to the redaction test. |
| `source/lambda/services/quotaIntelligenceAgent/tests/unit/fleet/test_scanner_summary_masking.py:14` | Base64 High Entropy String | Documentation example | The AWS documentation example secret key, used as input to the masking test, which checks that it is removed. |
| `source/lambda/services/quotaIntelligenceAgent/tests/unit/fleet/test_scanner_summary_masking.py:14` | Secret Keyword | Documentation example | The AWS documentation example secret key, used as input to the masking test, which checks that it is removed. |
| `source/lambda/services/quotaIntelligenceAgent/tests/unit/test_dynamodb_rules.py:350` | Secret Keyword | Placeholder | Dummy credentials (the word "testing") in the environment of a test subprocess. |
| `source/lambda/services/quotaIntelligenceAgent/tests/unit/test_request_increase.py:275` | AWS Access Key | Documentation example | The AWS documentation example access key id, used to test that free text is redacted. |
| `source/lambda/services/quotaIntelligenceAgent/tests/unit/test_sanitizer.py:34` | AWS Access Key | Documentation example | The AWS documentation example access key id, used to test the response sanitizer. |
| `source/lambda/services/quotaIntelligenceAgent/tests/unit/test_sanitizer.py:72, 73, 89` | Secret Keyword | Placeholder | Dummy values `secret123`, `key123` and `hidden` in sanitizer unit tests. |

A supplementary text search (not a scanner) over all files except the lock files and the license inventory found: only
synthetic 12-digit values (114 distinct values, each of which is the AWS documentation example 123456789012, a made-up
sequential number (four such numbers: 012345678901, 210987654321, 234567890123 and 987654321098), one repeated digit, a
digit followed by zeros, three four-digit blocks that are each one repeated digit, one four-digit block written three
times, or a number with a run of eight equal digits); no e-mail addresses other than obviously fictitious ones (the
example domains, and an address at `b.io` in two test files) and the contact address of the standard open source code of
conduct text; no private keys, chat-service tokens or cloud access keys apart from the documentation examples above;
placeholder chat webhooks in two test files (the host `hooks.slack.com` with dummy path segments);
`frontend/public/config.example.json` holds `REPLACE_ME` placeholders for the API address, the sign-in domain and the
client id, and the application name and tagline. All three npm lock files resolve every package from
`registry.npmjs.org` and carry integrity hashes, except 36 entries in the lock file of `source/resources` that are
copies bundled inside `aws-cdk-lib` and `@aws-cdk/cloud-assembly-schema`; the lock file marks them as bundled, so they
come with the package that contains them.

## 7. License review

Last run on 2026-10-09, on the tree of version 1.0.0 (section 13). The three npm lock files and the requirement files
`requirements-dev.txt` and the root `requirements.txt` of version 1.1.0 list the same packages at the same versions as
in version 1.0.0. The Python pins of the Lambda bundle named in section 1 changed, and no license tool has read the new
pins. `NOTICE` and `THIRD-PARTY-LICENSES` of the export list them with licenses that were read from the package metadata
on PyPI: certifi 2026.10.18 as "Mozilla Public License 2.0 (MPL 2.0)" (the row of certifi below is the review of
2026.7.22), strands-agents 1.48.0 as "Apache Software License" and the five OpenTelemetry packages as Apache-2.0.

Approved list used for this review: MIT, MIT-0, Apache-2.0, BSD-2-Clause, BSD-3-Clause, ISC, 0BSD, Python-2.0, PSF,
Unlicense, CC0-1.0, CC-BY-4.0, BlueOak-1.0.0, or an OR-combination that contains one of them. An AND-combination must
consist only of approved licenses. This solution itself is MIT-0.

Counts by license expression (license-checker; the project's own private packages are reported as UNLICENSED and are
excluded from the totals below):

- Root, 110 packages: MIT 81, Apache-2.0 14, BSD-2-Clause 6, ISC 6, Python-2.0 1, BSD-3-Clause 1, BlueOak-1.0.0 1.
- `source/resources`, 354 packages: MIT 277, ISC 38, BSD-3-Clause 15, Apache-2.0 14, BlueOak-1.0.0 4, BSD-2-Clause 2,
  (MIT OR CC0-1.0) 2, CC-BY-4.0 1, (MIT OR GPL-3.0-or-later) 1. license-checker does not list packages bundled inside
  another package, such as the dependencies shipped inside aws-cdk-lib.
- `frontend`, 1,351 packages: MIT 1140, ISC 50, CC0-1.0 42, Apache-2.0 37, BSD-2-Clause 36, BSD-3-Clause 32,
  (MIT OR CC0-1.0) 3, Unlicense 2, 0BSD 2, Python-2.0 1, CC-BY-4.0 1, BlueOak-1.0.0 1, MPL-2.0 1, BSD 1,
  (Apache-2.0 OR MPL-1.1) 1, (BSD-3-Clause OR GPL-2.0) 1.
- Python runtime set (`requirements.txt`) and development set (`requirements-dev.txt`) of the run of 2026-10-09:
  tables in the appendix.

Items that are not on the approved list, or are accepted only through the OR rule:

| Package | Version | License | Where it is used | Decision |
|---|---|---|---|---|
| certifi | 2026.7.22 (pinned now: 2026.10.18) | MPL-2.0 | Python, Lambda bundle (runtime) and development set | Accept. MPL-2.0 is a file-level license whose conditions apply to changed certifi files; it is installed unmodified and is not copied into this solution. Listed in `NOTICE` and `THIRD-PARTY-LICENSES`. |
| numpy | 2.5.3 | BSD-3-Clause AND 0BSD AND MIT AND Zlib AND CC0-1.0 | Python, Lambda bundle (runtime) | Accept. Zlib is not on the approved list but is a permissive, attribution-style license; all other parts are approved. Listed in `THIRD-PARTY-LICENSES`. |
| pathspec | 1.1.1 | MPL-2.0 | Python, development set only (not in the bundle) | Accept. Test and formatting tooling, not distributed. It is not in `THIRD-PARTY-LICENSES`, which inventories the npm lock files and the pinned bundle. |
| axe-core | 4.12.1 | MPL-2.0 | npm, `frontend`, reached through `react-scripts`, `eslint-config-react-app` and `eslint-plugin-jsx-a11y` (lint tooling) | Accept. Unmodified, not copied into this solution. Listed in `NOTICE` and `THIRD-PARTY-LICENSES`. |
| esprima | 1.2.5 | "BSD" (label in package metadata) | npm, `frontend`, nested under `jsonpath`, reached through `react-scripts` and `bfj` | Accept. The package's `LICENSE.BSD` contains the two-clause BSD text (retain the notice in source, reproduce it in binary distributions, with the usual disclaimer); treat as BSD-2-Clause. |
| case | 1.6.3 | (MIT OR GPL-3.0-or-later) | npm, `source/resources` build tooling | Accept under MIT through the OR rule. Listed in `NOTICE`. |
| node-forge | 1.4.0 | (BSD-3-Clause OR GPL-2.0) | npm, `frontend`, reached only through `react-scripts` | Accept under BSD-3-Clause through the OR rule. Listed in `NOTICE`. |
| harmony-reflect | 1.6.2 | (Apache-2.0 OR MPL-1.1) | npm, `frontend` | Accept under Apache-2.0 through the OR rule. Listed in `NOTICE`. |
| service-quota-agent, service-quota-agent-infrastructure, service-quota-agent-frontend | 1.0.0, 1.0.0, 3.0.0 | reported as UNLICENSED | The project's own `private` packages | Not third-party. The root and `source/resources` manifests declare MIT-0. The scanned `frontend/package.json` declared no `license` field (true positive, minor); the published one declares `"license": "MIT-0"`. |

`NOTICE` lists axe-core, case, certifi, harmony-reflect and node-forge as the packages whose licenses carry conditions
beyond attribution. Two further Python license strings worth noting are python-dateutil ("Apache Software License;
BSD License", a dual license in which both parts are approved) and typing_extensions (PSF-2.0, accepted as PSF).
License data comes from package metadata; not every package's license text was read.

## 8. Other automated checks that are part of the solution

The checks below were read, not run, for the scans of sections 2 to 6 (see section 10), except cfn-lint, which was run on the two spoke templates of this copy and on the synthesized hub and spoke demo templates (section 1), and the cdk-nag report of section 8, which a separate `cdk synth` run wrote.
Section 13 lists the Jest run, which includes the cdk-nag test.

**cdk-nag.** `source/resources/bin/app.ts` applies the AWS Solutions rule pack (`AwsSolutionsChecks`, verbose) to the
app. The Jest test "both stacks pass the cdk-nag AWS Solutions checks that bin/app.ts applies" in
`source/resources/__tests__/app.test.ts` synthesizes the main stack and the demo spoke stack with the same aspect and
asserts that there is no message at level error.

The report that cdk-nag writes was also read from two `cdk synth` runs of 2026-11-18, one of the main stack alone and
one of the main stack with the demo spoke stack (`-c deploySpokeDemo=true`), made on the development tree that the copy
was exported from. Neither run printed a cdk-nag error or warning, and the report has no non-compliant row for either
stack: the main stack has 52 suppressed rows and 95 compliant rows, and the demo spoke stack has 4 suppressed rows and 1
compliant row (one row is one rule and one finding, so one resource can have several rows).

The suppressions in `source/resources/lib/*.ts` are listed with the reason text of the code, copied character for character:

| Rule | Scope | Reason given in the code |
|---|---|---|
| AwsSolutions-IAM4 | Main stack (`service-quota-agent.stack.ts`) | AWS managed policies for Lambda logging and the S3 deployment custom resource |
| AwsSolutions-IAM5 | Main stack (`service-quota-agent.stack.ts`) | Audit exporter role: s3:PutObject is limited to the audit/ prefix of the archive bucket (a wildcard under it), and dynamodb:ListStreams is on * (the CDK stream event source adds it with the resource *). S3 deployment role (CDK BucketDeployment): the wildcard actions GetObject*, GetBucket* and List* on the CDK assets bucket of this account and Region and on the console bucket, plus DeleteObject* and Abort* on the console bucket, with all objects of both buckets (/*), and cloudfront:GetInvalidation and cloudfront:CreateInvalidation on *. Quota increase policy of the agent role (present only when AllowQuotaIncrease is true): servicequotas:RequestServiceQuotaIncrease on the quotas of this account in this Region, with the service code and quota code left open, under an aws:RequestedRegion condition equal to the stack Region. Agent and scanner roles: most Service Quotas read actions do not support resource-level permissions (GetServiceQuota and ListRequestedServiceQuotaChangeHistoryByQuota accept the quota ARN, but the product reads quotas across the whole account), and CloudWatch read APIs have none; the other wildcards of those two roles are described in the reasons set on them in quota-intelligence-agent.construct.ts |
| AwsSolutions-L1 | Main stack (`service-quota-agent.stack.ts`) | The runtime of the S3 deployment custom resource is chosen by the aws-cdk-lib version; the product's own Lambda functions (Exporter, Scanner, OrgSyncFunction, AgentFunction) run Python 3.12, the runtime the dependency bundle is built for |
| AwsSolutions-CFR1 | Main stack (`service-quota-agent.stack.ts`) | The console is used by the owner's own users; geo restriction is not a requirement |
| AwsSolutions-CFR2 | Main stack (`service-quota-agent.stack.ts`) | The distribution serves static files only; the API behind it has its own regional web ACL |
| AwsSolutions-CFR4 | Main stack (`service-quota-agent.stack.ts`) | The distribution uses the default *.cloudfront.net certificate, which does not allow choosing the minimum TLS version |
| AwsSolutions-COG2 | Main stack (`service-quota-agent.stack.ts`) | MFA is a stack parameter (MfaMode); OPTIONAL is the default so the first sign-in works without extra setup |
| AwsSolutions-COG3 | Main stack (`service-quota-agent.stack.ts`) | The template enables no Cognito advanced security add-on (no UserPoolAddOns); the pool has a 12-character password policy that requires lowercase, uppercase, numbers and symbols, administrator-created users only (AllowAdminCreateUserOnly), and MFA that is optional by default and required when the MfaMode parameter is REQUIRED (OFF is also an allowed value) |
| AwsSolutions-IAM4 | Agent role and scanner role, with children (`quota-intelligence-agent.construct.ts`) | AWS managed policies: AWSLambdaBasicExecutionRole for Lambda logging on both roles, and AWSXRayDaemonWriteAccess for X-Ray write access on the agent role only (the scanner role has no X-Ray managed policy) |
| AwsSolutions-IAM5 | Agent role and scanner role, with children (`quota-intelligence-agent.construct.ts`) | Both roles: most Service Quotas read actions do not support resource-level permissions (GetServiceQuota and ListRequestedServiceQuotaChangeHistoryByQuota accept the quota ARN, but the product reads quotas across the whole account), and CloudWatch read APIs have none; the spoke role is assumed under its one fixed name, in any account unless the account allow list is in use (AllowedSpokeAccountIds set and no organization listed); the SSM parameters are read under the stack path of this account and Region, and kms:Decrypt on the keys of this account and Region (key/*) is limited by a kms:ViaService condition to calls made through SSM in this Region; Bedrock foundation-model ARNs of the destination Regions of an inference profile cannot be listed, and the bedrock:InferenceProfileArn condition pins them to the configured profile; AWS Organizations read actions do not support resource-level permissions and are granted only when AllowedOrganizationIds is set. Agent role only: CloudTrail lookup, Trusted Advisor read, ec2:DescribeInstanceTypes (the instance type lookup of the what-if tool) and the X-Ray write statement that the CDK adds for active tracing (xray:PutTraceSegments and xray:PutTelemetryRecords) are on *; the SSM account parameters it writes are limited to the accounts/ path of the stack, and kms:Encrypt and kms:GenerateDataKey on key/* use the same kms:ViaService condition; the log query actions (logs:DescribeLogGroups, logs:StartQuery, logs:GetQueryResults, logs:StopQuery) are granted on every log group of this account and Region (log-group:*) with no condition; the template names no log group and does not narrow the statement to the /aws/lambda/ prefix, because the tool chooses the log groups at run time and its code, not IAM, limits the search to /aws/lambda/ log groups other than the agent's own. The quota increase statement is a separate policy of the agent role (present only when AllowQuotaIncrease is true): it names the quotas of this account in this Region and leaves the service code and quota code open |
| AwsSolutions-L1 | Agent function | Python 3.12 is the runtime the dependency bundle targets |
| AwsSolutions-APIG2 | API | Request validation is done in the Lambda (length, shape, prompt-injection patterns) |
| AwsSolutions-APIG4 and COG4 | API | A Cognito authorizer protects every route except the public /health check |
| AwsSolutions-IAM4 | API, limited to the AmazonAPIGatewayPushToCloudWatchLogs policy | AmazonAPIGatewayPushToCloudWatchLogs is the managed policy API Gateway needs for its logs |
| AwsSolutions-S2 | Audit archive bucket | Block public access is enabled in full |
| AwsSolutions-IAM5 | Bedrock invoke policy (`agent-policies.ts`) | Bedrock foundation-model ARNs of the destination Regions of an inference profile cannot be listed; the bedrock:InferenceProfileArn condition pins them to the configured profile |
| AwsSolutions-IAM5 | Organizations read policy (`org-access.ts`) | AWS Organizations read actions do not support resource-level permissions and are granted only when AllowedOrganizationIds is set; the reader role is assumed under its one fixed name in the discovery account |
| AwsSolutions-IAM5 | Demo spoke stack (`spoke-demo.stack.ts`) | The spoke role is read-only apart from the optional quota increase statement, which exists only when AllowIncreaseRequests is true: servicequotas:RequestServiceQuotaIncrease on the quotas of this account in any Region (service code and quota code left open), limited by an aws:RequestedRegion condition to IncreaseRegions, or to the stack Region when that is empty. The read statements use the action wildcards servicequotas:Get*, servicequotas:List* and elasticloadbalancing:Describe*, and are on * because most Service Quotas read actions do not support resource-level permissions (GetServiceQuota and ListRequestedServiceQuotaChangeHistoryByQuota accept the quota ARN, but the product reads quotas across the whole account), and CloudWatch, EC2, Elastic Load Balancing, CloudTrail and Support read APIs have none; the optional CloudWatch Logs query statement (EnableLogsInsights) is on * with no condition, so it covers every log group of the account in any Region |

The stack-level suppressions apply to every resource in that stack, which is broader than a per-resource suppression:
the stack-wide entries for `AwsSolutions-IAM4`, `AwsSolutions-IAM5` and `AwsSolutions-L1` of the main stack have no
`appliesTo`, so they would also hide a new finding of that rule anywhere in that stack.

The reasons are the text of the code; neither cdk-nag (which only requires ten characters) nor the Jest test checks
that a reason describes the resource. This document did not re-check each reason against the synthesized templates. The `AwsSolutions-S2` entry for the audit archive bucket
is not needed, because the report shows that rule as compliant for the bucket.

Point-in-time recovery is on for the state table and for the audit table, so `AwsSolutions-DDB3` needs no suppression.

**cfn-lint.** The synthesized templates carry cfn-lint ignore lists in their metadata, and tests assert them.
Main stack: W3005 (the CDK adds a DependsOn for each role next to the GetAtt that already orders it, needed for the
role's default policy) and W3045 (the access log bucket uses the LogDeliveryWrite ACL that CloudFront standard logging
requires). Demo spoke stack: W4001 (the included template's console parameter groups still name parameters that the
CDK fills in; only the console wizard reads them) and W8003 (a condition is constant on purpose because cross-stack
imports cannot be used in a condition). The code comment states that everything else cfn-lint reports must be fixed.

cfn-lint 1.39.1 reported no finding on `spoke/service-quota-agent-spoke.template.yaml` and
`spoke/service-quota-agent-org-onboarding.template.yaml` of this copy, and none on the hub template and the spoke demo
template that `cdk synth` wrote from the development tree that the copy was exported from (section 1).

**Inline IAM policies of `SpokeRole` and `OrgReaderRole`.** The CloudFormation Guard rule `IAM_NO_INLINE_POLICY_CHECK` flags a role that has an inline `Policies` block. Both roles have one:
`SpokeRole` in `spoke/service-quota-agent-spoke.template.yaml` and `OrgReaderRole` in `spoke/service-quota-agent-org-onboarding.template.yaml`; neither template uses a managed policy for them. The policies stay inline on purpose, and both templates say why in a comment above the policy:
the policy belongs to exactly this one role, which has a fixed name made for this solution, and no other principal uses it; it is not shared. A managed policy would add permissions to create and attach policies: to the deployer and to the role that deploys the template
as a StackSet (spoke role), or to the deployer of the stack (reader role). Each of the two roles also carries resource-level `Metadata` (`guard`, `SuppressedRules`, `IAM_NO_INLINE_POLICY_CHECK`), so that the rule is recorded as reviewed for that role.
The onboarding template carries a copy of the spoke template as the body of its StackSet, which holds the same comment and the same `Metadata`; a test in `scripts/tests/test_org_template.py` keeps the copy equal to the spoke template.
This document contains no run of CloudFormation Guard: the tool is not among the scans of section 1 and was not installed for this run.

## 9. Repolinter

This section is a dated record of the last repolinter run: 2026-10-09, on the earlier tree of version 1.0.0 (section 13),
with the default ruleset, on a copy without installed npm packages. No later run of this tool exists. On
2026-10-09 the earlier tree carried a license file, a README, a changelog, a contributing guide, a code of conduct and a
security policy at its root, and issue and pull request templates in a `.github` folder; in the published layout the
community files (the contributing guide, the code of conduct and the security policy) live at the repository root of the
host repository, not in the folder of the solution. Passed on 2026-10-09: the files named above existed, the README referenced the
license, no binaries were found, a test directory existed and the source files carried the license header; the issue and
pull request templates were found. Failed: `support-file-exists` (the earlier tree had no `SUPPORT` file),
`integrates-with-ci` (it had no CI configuration, only the issue and pull request templates and no workflow) and
`code-of-conduct-file-contains-email` (the scanned copy had no contact address in the code of conduct; one was added
afterwards). Two of repolinter's detection helpers (language and license detection) were not installed, so the rules
that depend on them were skipped. A first run on a copy that contained installed npm packages was discarded because the
header rule then walked those packages. Verdict for the two failures that were not fixed: community-health items, not
security findings; the solution defined its tests as npm scripts (`npm test`) and shipped no CI workflow, which can be
added if the publishing standard requires it.

## 10. What was not part of this scan

- checkov, CloudFormation Guard and gitleaks were not run. cdk-nag was not run as a scanner of its own by the commands
  of section 2: section 8 reads the code, quotes the report of the separate `cdk synth` runs, and the Jest suite asserts
  that no error remains. cfn-lint was run on the two spoke templates of this copy and on the hub and demo templates that
  `cdk synth` writes from the development tree (section 1). The Jest suite, which includes the cdk-nag test, was run on
  the development tree on 2026-11-18 and not on the copy (section 13). The solution runs cfn-lint on the spoke templates
  and the Jest suite through its own commands (see "Testing without AWS" in the README).
- The Python unit tests were not part of the scan. They are run separately (`npm run test:python`).
- pip-licenses, license-checker and repolinter have no run for version 1.1.0 (section 13). The license inventory
  (section 7 and the appendices) names every package that pip-audit resolved for the agent's `requirements.txt` and
  `requirements-dev.txt` on 2026-11-18, but not always at the version that pip resolved then: the inventory names
  another version for 20 of the 49 packages of `requirements.txt` alone and for 22 of the 64 packages of
  `requirements.txt` and `requirements-dev.txt` together; it does not name the seven packages that the root
  `requirements.txt` adds with `cfn-lint`: `cfn-lint`, `jsonpatch`, `jsonpointer`, `mpmath`, `networkx`, `regex` and
  `sympy`.
- Coverage is by target. Bandit read the Lambda source and `scripts` only, and the four Semgrep packs of section 4.1
  read `source/resources/lib`, the Lambda source and `frontend/src` only. The three broader packs of section 4.2 and
  detect-secrets read every file of the copy (detect-secrets without the npm lock files). The Lambda tests under
  `source/lambda/services/quotaIntelligenceAgent/tests`, `source/resources/bin`, `source/resources/__tests__`,
  `frontend/public` and the CloudFormation templates under `spoke` were read by the broader Semgrep packs and by
  detect-secrets, and by neither Bandit nor the four packs.
- `npm audit fix` and `npm audit fix --dry-run` were not run; the fixes quoted in section 5.2 are the ones that the
  audit report names.
- License conclusions rely on package metadata and, for esprima, the license file; not every license text was read.
- Semgrep rule packs and npm and Python advisory databases change over time; results are valid for the dates of the runs
  (2026-11-18, and 2026-11-19 and 2026-11-24 for the repeated Semgrep runs).

## 11. Residual risks and hardening

These come from the README, `docs/ISOLATION.md`, `docs/AUDIT.md` and the security policy; none is a scanner finding.

- **One deployment is one trust domain.** All signed-in users share one user pool, one agent role in the hub account
  and one model quota. Isolation protects people from each other's sessions and records; it does not make the
  deployment safe to share between unrelated customers or organizations. Deploy one stack per tenant.
- **Approvers see everything.** Members of the approver group can read every user's runs and audit events and every
  registered account. Keep the group small.
- **Spoke roles are read-only but broad.** A user allowed to use an account can ask the agent about anything that the
  role's read permissions reveal. Account ids are not treated as secrets and can appear in replies.
- **The model is not a security boundary.** Prompt-attack filtering is on at high strength for input, but authorization never depends
  on what the model says; it is enforced in the Lambda and the tools from the validated token claims.
  Model answers are masked of AWS access keys, of a secret key written after a key marker and of the account id inside an ARN at four call sites of
  `ResponseSanitizer.sanitize_text`, which serve five outputs: `run_chat_turn` in `api/chat.py` masks the chat answer of `POST /query` and the answer of the
  direct invoke (the handler `_handle_direct` in `lambda_handler.py` calls the same function); `api/proactive.py` masks the text of a proactive
  analysis (the audit record and the alert are made from the masked text); `integrations/slack_handler.py` masks the Slack reply; `fleet/scanner.py` masks the summary
  that a scheduled scan hands to the notifier plug-ins. A bare 12-digit account id is not masked. The filter is a backstop and finds nothing else: the session history and
  the tool results in it are not masked, and log lines do not pass through it.
- **Authentication defaults.** MFA is optional by default (the COG2 suppression) and Cognito threat protection is not
  enabled (COG3). For production, set `MfaMode` to required and review the password and user-creation policy.
- **Edge.** The CloudFront distribution uses the default certificate, so the minimum TLS version cannot be chosen
  (CFR4) and there is no geographic restriction (CFR1).
- **Audit limits.** Prompt and answer text are not stored (only hashes and lengths, unless a redacted prefix is turned
  on); tool arguments and results are not stored; reads made in AWS appear in CloudTrail, not in the audit table;
  model invocation logging is a separate account setting that this stack does not manage. A failed audit write does
  not stop a chat answer (it raises an alarm), except for quota increase requests, which are refused when their audit
  record cannot be written.
- **Tamper evidence limits.** In governance lock mode an account administrator can bypass retention, there is no
  copy in a second account, and the archive can have a gap if the exporter is down for longer than the 24-hour stream
  retention. Use compliance mode and a replicated bucket in another account if you need those guarantees.
- **Data location depends on `ModelId`.** Since version 1.1.0 the default is a global inference profile, which may
  process requests in any supported commercial Region (the tree of version 1.0.0 used `us.` profiles). Use a profile
  with a geography prefix to keep processing inside one geography, and check the profile you use against your own
  data-protection requirements.
- **Quota increase requests are off by default** (`AllowQuotaIncrease=false`). When on, only approvers can use them and
  the event is audited before the AWS call. In the chat, the first call for a request only prepares it, and a later
  message of the same approver within 10 minutes submits it (a safeguard against one steered answer, not an
  authentication of the person). A request above five times the current value (`MAX_QUOTA_INCREASE_MULTIPLE`) is refused
  and the chat tool has no way around the cap; the cap is not checked for a quota whose current value is 0. The pipeline
  route (`POST /pipeline`) has its own Act step: when the request body sets `auto_increase` to true, the flag is on and
  the caller is an approver, the step submits an increase to 1.5 times the current value for each adjustable quota at 80
  percent use or more, at most 5 a run, in one call and without a second message; every other check of the tool applies
  to it (approver, adjustable quota, cap, pending request, audit record before the call). Otherwise the run only
  recommends. The console always sends `auto_increase` as false. For an account that you registered, its spoke role must
  also allow increases: the stack parameter `AllowIncreaseRequests` is false by default and adds
  `servicequotas:RequestServiceQuotaIncrease` to the role only when it is true. The statement is limited to the quotas of the
  account of the role (the quota resource type `arn:<partition>:servicequotas:*:<account>:*/*`) and to the Regions that the parameter
  `IncreaseRegions` lists, or to the Region of the spoke stack when the parameter is empty, because the role is global; list every
  Region that you registered for the account. On the hub, the statement of the same kind covers the quotas of the hub account in the
  Region of the stack, and exists only when the stack parameter `AllowQuotaIncrease` is true. Neither path has been run on AWS with
  the flag on.
- **Sample status.** This is sample code. Review the IAM policies in `source/resources/lib/agent-policies.ts` and
  `spoke/service-quota-agent-spoke.template.yaml` and map them to your own requirements before using it with production
  accounts.
- **Front-end build tooling.** The frontend build tool carries the known advisories listed in section 5.2; build on
  a trusted machine and do not expose the development server.

## 12. Status of the items found

1. The stale `requirements.lock` and `requirements-dev.lock` of the agent (178 advisory records in 19 packages in the
   scan of 2026-10-09; the build did not use them): removed. The tree of version 1.1.0 has no lock file of that kind.
2. `"license": "MIT-0"` in `frontend/package.json`: present.
3. `aws-cdk-lib` 2.233.0 and `jest` 30.2.0 (development dependencies of the CDK app): the exact pins are kept because
   the deployed sample was built and tested with them, and the advisories concern code paths the app does not use
   (section 5.2). Raising `aws-cdk-lib` to 2.277.0 or later, regenerating the lock file and re-running the Jest suite is
   the recommended next step before any production use. For `jest`, `ts-jest` and `@types/jest` the audit offers only
   downgrades (version 26.6.3 for `jest`, version 26.5.6 for `ts-jest` and version 28.1.8 for `@types/jest`), which were
   not applied.
4. The `react-scripts` advisories of the console build tooling: open, no usable automatic fix for `react-scripts` itself
   (section 5.2); they do not reach the browser application.
5. The Slack post helper: done. `post_json` in `slack_notifier.py` refuses a URL that is not https before it builds the
   request, and the call line carries `# nosec B310` and the comment above it gives the reason (section 3). Optional
   hardening, not done: repeat the host allow list inside `post_json`, where it is applied now in `_webhook_url()` only;
   narrow the exception at `tools/correlate_events.py:155`.
6. The inline IAM policies of `SpokeRole` and `OrgReaderRole`: kept inline, with the justification in a comment above
   each policy and a `guard` `Metadata` suppression on each role (section 8).
7. The warnings of the broader Semgrep packs (section 4.2): judged, none changed. The hardening suggestion for `.npmrc`
   is not applied.
8. A `SUPPORT` file and a CI workflow: not provided. This is sample code without support; the tests run through the npm
   scripts described in the README.

## 13. Changes after 2026-10-09

Version 1.1.0 changed the tree after the first scans of 2026-10-09, which covered the tree of version 1.0.0. This
section says which checks were run for 1.1.0 and which were not, what changed in the suppressions and which residual
risks are new.

| Check | Run for 1.1.0 | Note |
|---|---|---|
| Bandit, Semgrep (four packs), detect-secrets | yes, 2026-11-18, and again on 2026-11-19 on the tree with the new file names and on 2026-11-24 on the tree that is published, with the same results | Sections 2, 3, 4.1 and 6. Same tools, versions and commands as on 2026-10-09; the results describe the tree of version 1.1.0. Compared with 2026-10-09: Bandit 958 issues in 22,629 lines of code (247 issues in 11,055 lines), Semgrep 0 findings on 301 files (0 on 195 files), detect-secrets 13 hits in 9 files (11 hits in 6 files). The tree has more code and more tests, and the review markers of section 3 hide results from the first two tools and from detect-secrets. |
| Bandit with `--ignore-nosec`; Semgrep broader packs and the run with `--disable-nosem`; detect-secrets without the allow-list filter | yes, 2026-11-18, new in this refresh, and again on 2026-11-19 on the tree with the new file names and on 2026-11-24 on the tree that is published, with the same results | Sections 3, 4.2 and 6. They show what the markers hide and what other packs report. |
| pip-audit, npm audit | yes, 2026-11-18 | Sections 5.1 and 5.2. pip-audit covered four requirement files and found nothing: the agent `requirements.txt` (49 packages), `constraints.txt` (50) and the root `requirements.txt` (71) are as large as on 2026-10-09, and `requirements-dev.txt` is the pinned file of the tree (64 packages) and the same file as in version 1.0.0; only the copy scanned on 2026-10-09, before publication, had open lower bounds (73 packages resolved then). The Python pins of the bundle were raised (section 1). npm audit read the lock files (`--package-lock-only`); the lock files list the same packages as in version 1.0.0, and the counts differ from the earlier scans (section 5.2 says what is and is not established). |
| cfn-lint on the two spoke templates | yes, 2026-11-18, on this copy, no findings | `cfn-lint spoke/service-quota-agent-spoke.template.yaml spoke/service-quota-agent-org-onboarding.template.yaml`, the command of the README ("Testing without AWS"), with cfn-lint 1.39.1. |
| cfn-lint on the hub and demo templates | yes, run on 2026-11-18 on the development tree that the copy was exported from, no findings; not run on the copy | `cfn-lint` on `service-quota-agent.template.json` and `service-quota-agent-spoke-demo.template.json`, which `cdk synth` wrote from that tree (section 1). |
| Jest suite with cdk-nag | yes, run on the development tree on 2026-11-18, not on this copy: 13 suites, 288 tests passed, 0 failed | `npx jest --coverage=false --maxWorkers 2` in `source/resources` of the commit that the copy was exported from. The suite fails on any new cdk-nag error (the test asserts that no message of level error remains); cdk-nag itself refuses a suppression whose reason is shorter than ten characters. |
| pip-licenses, license-checker | no | Section 7 and the appendices are results of 2026-10-09 on the tree of version 1.0.0. |
| repolinter | no | Section 9 is the result of 2026-10-09 on the tree of version 1.0.0. |
| CloudFormation Guard, checkov, gitleaks | no | Section 10. |

New or changed cdk-nag suppressions are part of the table in section 8: two `AwsSolutions-IAM5` exceptions (the Amazon
Bedrock statements and the AWS Organizations read actions), the reasons of the Service Quotas statements (the quota increase statement names the quotas of the account), and the removal of `AwsSolutions-DDB3`.

Residual risks that are new in 1.1.0:

- **Organization-wide trust.** With `AllowedOrganizationIds` set, the hub roles may assume the role name
  `ServiceQuotaAgentSpokeRole` in any account, because an organization id cannot be written into an IAM resource ARN.
  Multi-Account Quota Agent enforces `AllowedOrganizationIds` and `AllowedSpokeAccountIds` at read time, and the trust policy of each
  spoke role remains the boundary. The account whose reader role you register can list every account, name and OU of
  the organization, and whoever controls OU placement controls which accounts can be imported. A delegated administrator
  for CloudFormation StackSets has full deploy rights across the organization.
- **The external id of an organization** is shared by every account of the organization and is not a secret.
  AWS does not document that CloudFormation hides a StackSet parameter in the output of `describe-stack-set`, and the
  trust policy of the spoke role in each member account contains it, so assume that anyone who can describe the stack
  set, its member stacks or those roles can read it.
- **Data location depends on `ModelId`** (see section 11).
- **Partly run on AWS.** Three checks of the Maturity table of the README have the status Partly run (2026-10-13, in a
  sandbox organization with one member account). The fleet trust shape (`TrustMode=PrincipalArnCondition`): the agent
  role and the scanner role of the hub assumed the spoke role of the member, and an administrator session of the hub
  account was refused even with the right external id. The onboarding stack: it created its StackSet from the management
  account, with one current instance. The reader role: discovery worked from the hub itself (the management account) and
  through the reader role of a delegated administrator. Not run: a role in a third account, a wrong external id
  presented by an allowed hub role, accounts that join, leave or move, an organizational unit as target, a StackSet
  created from a delegated administrator, and discovery through a resource-based delegation policy. The Maturity table
  lists each check with its status and date.

- **Changes after the live runs.** The latest run on AWS that the status table of the README records is dated
  2026-10-16. These changes were made after that date: the narrower quota increase permission, the `IncreaseRegions`
  parameter, the inline-policy comments and `Metadata` of the three role definitions that carry them (the spoke role,
  its copy in the StackSet body of the organization onboarding template, and the organization reader role), the bounded
  parameter patterns, the https check of the Slack post helper, the CORS header rule, the masking of the Slack reply and
  of the scan summary, and the Region name check. They were checked offline (tests and cfn-lint); no live run covers
  them.

## Appendix A. Python runtime dependencies (pip-licenses, `requirements.txt` installed)

Result of the run of 2026-10-09 (section 13).

The pins of the shipped bundle (`source/resources/bundling/constraints.txt`) differ from the versions of this list in
eight packages: `certifi` 2026.10.18 (2026.7.22 in the list), `opentelemetry-api` 1.45.2 (1.45.1 in the list),
`opentelemetry-instrumentation` 0.66b2 (0.66b1 in the list), `opentelemetry-instrumentation-threading` 0.66b2 (0.66b1 in
the list), `opentelemetry-sdk` 1.45.2 (1.45.1 in the list), `opentelemetry-semantic-conventions` 0.66b2 (0.66b1 in the
list), `pycparser` 3.1 (3.11 in the list) and `strands-agents` 1.48.0 (1.42.0 in the list). Section 5.1 and
`THIRD-PARTY-LICENSES` list the shipped pins.

| Name                                    | Version     | License                                            |
|-----------------------------------------|-------------|----------------------------------------------------|
| s3transfer                              | 0.19.2      | Apache Software License                            |
| strands-agents                          | 1.42.0      | Apache Software License                            |
| watchdog                                | 6.0.0       | Apache Software License                            |
| python-dateutil                         | 2.9.0.post0 | Apache Software License; BSD License               |
| boto3                                   | 1.43.109    | Apache-2.0                                         |
| botocore                                | 1.43.110    | Apache-2.0                                         |
| opentelemetry-api                       | 1.45.1      | Apache-2.0                                         |
| opentelemetry-instrumentation           | 0.66b1      | Apache-2.0                                         |
| opentelemetry-instrumentation-threading | 0.66b1      | Apache-2.0                                         |
| opentelemetry-sdk                       | 1.45.1      | Apache-2.0                                         |
| opentelemetry-semantic-conventions      | 0.66b1      | Apache-2.0                                         |
| python-multipart                        | 0.0.32      | Apache-2.0                                         |
| packaging                               | 26.3        | Apache-2.0 OR BSD-2-Clause                         |
| cryptography                            | 50.0.2      | Apache-2.0 OR BSD-3-Clause                         |
| httpx                                   | 0.28.1      | BSD License                                        |
| wrapt                                   | 2.5.0       | BSD-2-Clause                                       |
| click                                   | 8.5.0       | BSD-3-Clause                                       |
| httpcore                                | 1.0.9       | BSD-3-Clause                                       |
| idna                                    | 3.20        | BSD-3-Clause                                       |
| pycparser                               | 3.11        | BSD-3-Clause                                       |
| python-dotenv                           | 1.2.4       | BSD-3-Clause                                       |
| sse-starlette                           | 3.5.0       | BSD-3-Clause                                       |
| starlette                               | 1.7.0       | BSD-3-Clause                                       |
| uvicorn                                 | 0.54.0      | BSD-3-Clause                                       |
| numpy                                   | 2.5.3       | BSD-3-Clause AND 0BSD AND MIT AND Zlib AND CC0-1.0 |
| PyJWT                                   | 2.15.1      | MIT                                                |
| annotated-types                         | 0.8.0       | MIT                                                |
| anyio                                   | 4.15.1      | MIT                                                |
| attrs                                   | 26.1.0      | MIT                                                |
| httpx-sse                               | 0.4.3       | MIT                                                |
| jsonschema                              | 4.26.0      | MIT                                                |
| jsonschema-specifications               | 2025.9.1    | MIT                                                |
| pydantic                                | 2.14.0      | MIT                                                |
| pydantic-settings                       | 2.15.0      | MIT                                                |
| pydantic_core                           | 2.50.0      | MIT                                                |
| referencing                             | 0.37.0      | MIT                                                |
| rpds-py                                 | 2026.9.1    | MIT                                                |
| typing-inspection                       | 0.4.4       | MIT                                                |
| urllib3                                 | 2.8.0       | MIT                                                |
| PyYAML                                  | 6.0.3       | MIT License                                        |
| docstring_parser                        | 0.18.0      | MIT License                                        |
| h11                                     | 0.16.0      | MIT License                                        |
| jmespath                                | 1.1.0       | MIT License                                        |
| mcp                                     | 1.30.0      | MIT License                                        |
| six                                     | 1.17.0      | MIT License                                        |
| slack_bolt                              | 1.30.0      | MIT License                                        |
| slack_sdk                               | 3.45.0      | MIT License                                        |
| cffi                                    | 2.1.1       | MIT-0                                              |
| certifi                                 | 2026.7.22   | Mozilla Public License 2.0 (MPL 2.0)               |
| typing_extensions                       | 4.16.0      | PSF-2.0                                            |

## Appendix B. Python packages added by `requirements-dev.txt` (not in the Lambda bundle)

Result of the run of 2026-10-09 (section 13). The list comes from the `requirements-dev.txt` of
the scanned copy of that day, which had open lower bounds and also installed black, mypy and ruff. The
`requirements-dev.txt` of version 1.1.0, the same file as in version 1.0.0, pins moto, pytest and three pytest plug-ins on top of the runtime pins, and the
root `requirements.txt` adds `requests` and `cfn-lint`; `cfn-lint` and its dependencies are not in this inventory.

| Name                                    | Version     | License                                            |
|-----------------------------------------|-------------|----------------------------------------------------|
| requests                                | 2.34.2      | Apache Software License                            |
| coverage                                | 7.16.2      | Apache-2.0                                         |
| moto                                    | 5.2.3       | Apache-2.0                                         |
| pytest-asyncio                          | 1.4.0       | Apache-2.0                                         |
| responses                               | 0.26.3      | Apache-2.0                                         |
| Pygments                                | 2.21.0      | BSD-2-Clause                                       |
| MarkupSafe                              | 3.0.4       | BSD-3-Clause                                       |
| Werkzeug                                | 3.1.9       | BSD-3-Clause                                       |
| ast_serialize                           | 0.12.1      | MIT                                                |
| black                                   | 26.10.0     | MIT                                                |
| charset-normalizer                      | 3.5.2       | MIT                                                |
| iniconfig                               | 2.3.1       | MIT                                                |
| librt                                   | 0.16.0      | MIT                                                |
| mypy                                    | 2.4.0       | MIT                                                |
| mypy_extensions                         | 1.1.0       | MIT                                                |
| platformdirs                            | 4.12.4      | MIT                                                |
| pytest                                  | 9.1.1       | MIT                                                |
| pytest-cov                              | 7.1.0       | MIT                                                |
| ruff                                    | 0.16.10     | MIT                                                |
| xmltodict                               | 1.0.4       | MIT                                                |
| pluggy                                  | 1.6.0       | MIT License                                        |
| pytest-mock                             | 3.16.0      | MIT License                                        |
| pytokens                                | 0.4.1       | MIT License                                        |
| pathspec                                | 1.1.1       | Mozilla Public License 2.0 (MPL 2.0)               |

This document is part of this solution and is released under the license of this solution (MIT-0).
