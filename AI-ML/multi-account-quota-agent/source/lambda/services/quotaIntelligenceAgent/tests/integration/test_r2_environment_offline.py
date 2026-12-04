# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The environment the code reads against the environment the stack sets.

settings.KNOWN_ENVIRONMENT says which variables the code reads (test_settings_inventory.py proves it is complete and has no
stale row). This file adds the other side: every variable the infrastructure constructs put into a Lambda function is known to
the code, and every variable the code reads is either set by a construct, provided by the Lambda runtime, or optional with a
default that is safe when it is missing. A new read without any of the three fails here.

The construct comparison runs when the infrastructure code is part of the tree (source/resources/lib/org-access.ts); set
QS_R2_CDK_LIB to check a copy of source/resources/lib.
"""

import ast
import os
import pathlib
import re

import pytest

from settings import KNOWN_ENVIRONMENT

PY_ROOT = pathlib.Path(__file__).resolve().parents[2]
SRC = PY_ROOT / 'src'
CDK_LIB = pathlib.Path(os.environ.get('QS_R2_CDK_LIB') or PY_ROOT.parents[2] / 'resources' / 'lib')

# Set on the process by the code itself for a library, never configuration.
SET_BY_CODE = {'OTEL_PYTHON_CONTEXT', 'OTEL_SDK_DISABLED'}
PROVIDED_BY_LAMBDA = {'AWS_REGION', 'AWS_LAMBDA_FUNCTION_NAME', 'AWS_LAMBDA_LOG_GROUP_NAME'}
# Optional: the code has a default, and the stack leaves the default in place unless an operator sets the variable by hand.
OPTIONAL_WITH_DEFAULT = {
    'CRITICAL_THRESHOLD': '90.0', 'WARN_THRESHOLD': '80.0', 'FLEET_AUDIT_TOP_N': '10', 'MAX_OUTPUT_TOKENS': '1536',
    'MAX_QUOTA_INCREASE_MULTIPLE': '5', 'OWN_LOG_GROUPS': "''", 'QUOTA_LIST_TTL_SECONDS': '14400',
    'REGISTRY_CACHE_SECONDS': '10', 'SCAN_BUDGET_SECONDS': 'DEFAULT_SCAN_BUDGET_SECONDS', 'SLACK_ALERT_CHANNEL': 'None',
    'SLACK_BOT_TOKEN': 'None', 'SLACK_SIGNING_SECRET': 'None',
}
# The one variable without a default; the construct of the audit archive sets it on the exporter function.
SET_ON_ANOTHER_FUNCTION = {'AUDIT_ARCHIVE_BUCKET'}


def env_blocks(text):
    """(shared, agent extras, organization names) of the Lambda environments in the constructs."""
    shared = re.search(r'const sharedEnvironment: Record<string, string> = \{(.*?)\n    \};', text, re.DOTALL)
    agent = re.search(r'environment: \{\s*\.\.\.sharedEnvironment,(.*?)\n      \},\n      logGroup', text, re.DOTALL)
    assert shared and agent, 'the environment blocks of the agent construct changed shape'
    return (set(re.findall(r'^\s{6}([A-Z][A-Z0-9_]+)[:,]', shared.group(1), re.M)),
            set(re.findall(r'^\s{8}([A-Z][A-Z0-9_]+)[:,]', agent.group(1), re.M)))


def organization_names(text):
    block = re.search(r'organizationEnvironment\(\)[^{]*\{\s*return \{(.*?)\n  \};', text, re.DOTALL)
    assert block
    return set(re.findall(r'^\s{4}([A-Z][A-Z0-9_]+)[:,]', block.group(1), re.M))


@pytest.fixture(scope='module')
def stack_environment():
    if not (CDK_LIB / 'org-access.ts').is_file():
        if os.environ.get('QS_R2_CDK_LIB'):
            pytest.skip('QS_R2_CDK_LIB does not contain org-access.ts')
        pytest.fail(f'the infrastructure files are missing from the repository tree: {CDK_LIB}')
    shared, agent = env_blocks((CDK_LIB / 'quota-intelligence-agent.construct.ts').read_text())
    organizations = organization_names((CDK_LIB / 'org-access.ts').read_text())
    return {'shared': shared, 'agent': shared | agent | organizations | {'ORG_SYNC_FUNCTION'},
            'scanner': set(shared), 'org_sync': shared | organizations}


def test_every_variable_a_construct_sets_is_known_to_the_code(stack_environment):
    everything = stack_environment['agent'] | stack_environment['scanner'] | stack_environment['org_sync']
    assert everything - KNOWN_ENVIRONMENT.keys() - SET_BY_CODE == set()


def test_every_variable_the_code_reads_is_set_provided_or_optional(stack_environment):
    set_by_stack = stack_environment['agent']
    unaccounted = (set(KNOWN_ENVIRONMENT) - set_by_stack - PROVIDED_BY_LAMBDA - set(OPTIONAL_WITH_DEFAULT)
                   - SET_ON_ANOTHER_FUNCTION)
    assert not unaccounted, f'read by the code, set by no construct, no default recorded here: {sorted(unaccounted)}'


def test_the_optional_variables_really_have_a_default_in_the_code():
    for name, default in OPTIONAL_WITH_DEFAULT.items():
        reads = [(p, n) for p in SRC.rglob('*.py') for n in ast.walk(ast.parse(p.read_text()))
                 if isinstance(n, ast.Call) and n.args and isinstance(n.args[0], ast.Constant) and n.args[0].value == name]
        assert reads, f'{name} is not read by any call: remove it from the optional list and from KNOWN_ENVIRONMENT'
        for path, call in reads:
            has_default = len(call.args) > 1 or any(k.arg == 'default' for k in call.keywords)
            wrapped = path.name in ('slack.py',)       # SLACK_*: no value means "no Slack integration", handled by the caller
            assert has_default or wrapped or name.startswith('SLACK_'), f'{name} has no default in {path.name}:{call.lineno}'


def test_the_variables_only_one_function_needs_are_set_on_that_function(stack_environment):
    """The scanner and OrgSync get the shared environment (and OrgSync the organization names); the API variables stay on
    the agent. The code of the scanner must therefore not need them."""
    api_only = {'FLEET_SCANNER_FUNCTION', 'ORG_SYNC_FUNCTION', 'MODEL_INPUT_USD_PER_MILLION', 'MODEL_OUTPUT_USD_PER_MILLION',
                'PROMPT_ACCOUNT_LIST_MAX', 'CORS_ALLOWED_ORIGINS', 'USER_DAILY_MAX_REQUESTS', 'USER_DAILY_MAX_TOKENS'}
    assert api_only <= stack_environment['agent'] and not api_only & stack_environment['scanner']
    scanner_modules = ['fleet/scanner.py', 'fleet/detect.py', 'fleet/summary.py', 'fleet/budget.py', 'workloads/schedule.py',
                       'workloads/snapshot.py', 'workloads/store.py', 'accounts/org_sync.py', 'accounts/org_discovery.py']
    for module in scanner_modules:
        text = (SRC / module).read_text()
        for name in api_only:
            assert f"'{name}'" not in text, f'{module} reads {name}, which only the agent function has'


def test_org_sync_has_the_organization_names_and_the_scanner_does_not(stack_environment):
    organization = {'ORG_READER_ROLE_NAME', 'ORG_MAX_MEMBERS', 'ORG_VERIFY_BATCH'}
    assert organization <= stack_environment['org_sync'] and organization <= stack_environment['agent']
    assert not organization & stack_environment['scanner']
    both_lists = {'ALLOWED_ORGANIZATION_IDS', 'ALLOWED_SPOKE_ACCOUNT_IDS'}
    for function in ('agent', 'scanner', 'org_sync'):
        assert both_lists <= stack_environment[function], function       # the registry enforces them wherever it is read
