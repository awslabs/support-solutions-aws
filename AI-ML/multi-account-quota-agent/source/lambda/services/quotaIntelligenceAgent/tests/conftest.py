# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Pytest configuration and shared fixtures.

The Lambda bundle copies `src/*` flat to /var/task, so runtime code uses bare imports
(`from context import ...`). Tests import the same code as `src.context`. If both
spellings loaded separate copies of a module, module state (the request-context
contextvar, caches, exception classes) would exist twice and isinstance checks and
context lookups would silently disagree. The finder below makes every `src.<name>`
import resolve to the already-loaded bare `<name>` module.
"""

import importlib
import importlib.abc
import importlib.util
import os
import sys

import pytest

os.environ.setdefault('AWS_DEFAULT_REGION', 'us-east-1')
os.environ.setdefault('AWS_REGION', 'us-east-1')

_SRC_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', 'src'))
_TESTS_DIR = os.path.dirname(__file__)
for _path in (_SRC_DIR, _TESTS_DIR):
    if _path not in sys.path:
        sys.path.insert(0, _path)


class _SrcAliasFinder(importlib.abc.MetaPathFinder, importlib.abc.Loader):
    def find_spec(self, fullname, path=None, target=None):
        if not fullname.startswith('src.'):
            return None
        bare = fullname[len('src.'):]
        if importlib.util.find_spec(bare) is None:
            return None
        return importlib.util.spec_from_loader(fullname, self)

    def create_module(self, spec):
        return importlib.import_module(spec.name[len('src.'):])

    def exec_module(self, module):
        """The bare module is already executed."""


sys.meta_path.insert(0, _SrcAliasFinder())


@pytest.fixture(autouse=True)
def _isolated_environment(monkeypatch):
    """No test may reach a real AWS account or inherit deployment settings from the shell."""
    for name in ('AWS_PROFILE', 'AWS_SESSION_TOKEN'):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv('AWS_ACCESS_KEY_ID', 'testing')
    monkeypatch.setenv('AWS_SECRET_ACCESS_KEY', 'testing')
    monkeypatch.setenv('AWS_DEFAULT_REGION', 'us-east-1')
    monkeypatch.setenv('AWS_REGION', 'us-east-1')
    for name in ('AUDIT_TABLE', 'STATE_TABLE', 'CORS_ALLOWED_ORIGINS', 'ALLOW_QUOTA_INCREASE', 'QS_PLUGINS',
                 'BEDROCK_GUARDRAIL_ID', 'PROACTIVE_MODEL_ID', 'FLEET_SCANNER_FUNCTION', 'SLACK_BOT_TOKEN',
                 'SLACK_SIGNING_SECRET', 'SLACK_ALERT_CHANNEL', 'USER_DAILY_MAX_REQUESTS', 'USER_DAILY_MAX_TOKENS',
                 'PROACTIVE_COOLDOWN_SECONDS', 'PROACTIVE_DAILY_MAX', 'SESSION_MAX_MESSAGES', 'SESSION_TTL_SECONDS',
                 # Names of the model, organization and workload settings: a developer shell or a deployed stack must not leak them into a test.
                 'MODEL_ID', 'MODEL_INPUT_USD_PER_MILLION', 'MODEL_OUTPUT_USD_PER_MILLION', 'ALLOWED_ORGANIZATION_IDS',
                 'ALLOWED_SPOKE_ACCOUNT_IDS', 'ORG_SYNC_FUNCTION', 'ORG_READER_ROLE_NAME', 'ORG_MAX_MEMBERS',
                 'ORG_VERIFY_BATCH', 'PROMPT_ACCOUNT_LIST_MAX', 'FLEET_SCAN_SCHEDULE', 'REGISTRY_LIST_CACHE_SECONDS'):
        monkeypatch.delenv(name, raising=False)
    # There is no built-in model id or price any more: a missing MODEL_ID is a configuration error and a model without a
    # price is unpriced. Tests that exercise the chat path without caring which model it is run against
    # the default stack: the default model id with the two list prices the template supplies for it. Tests of the
    # configuration itself delete or replace these.
    monkeypatch.setenv('MODEL_ID', 'global.anthropic.claude-sonnet-4-6')
    monkeypatch.setenv('MODEL_INPUT_USD_PER_MILLION', '3')
    monkeypatch.setenv('MODEL_OUTPUT_USD_PER_MILLION', '15')


@pytest.fixture(autouse=True)
def _dynamodb_requests_follow_the_service_rules(request, monkeypatch):
    """Check every DynamoDB request a test makes against the rules that moto does not enforce (tests/ddb_rules.py).

    The in-memory fake accepts a filter on a key attribute, a reserved word without a placeholder or a placeholder nobody
    uses; the service rejects all of them. Violations are collected and fail the test that made the request at its end (a
    raise inside the request could be swallowed by a fail-open caller such as the audit writer). A test that makes such a
    request on purpose, to show that the guard sees it, carries the marker `ddb_violations_expected`."""
    from tests import ddb_rules

    violations = ddb_rules.record_violations(monkeypatch)
    yield
    if request.node.get_closest_marker('ddb_violations_expected'):
        return
    assert not violations, 'DynamoDB would reject this request:\n  ' + '\n  '.join(sorted(set(violations)))


@pytest.fixture(autouse=True)
def _no_degraded_features_leak_between_tests():
    """The per-container registry of switched-off model features (agent.model_capabilities.DEGRADED) is process state."""
    from agent.model_capabilities import DEGRADED
    DEGRADED.clear()
    yield
    DEGRADED.clear()


def pytest_configure(config):
    config.addinivalue_line('markers', 'unit: Unit tests')
    config.addinivalue_line('markers', 'integration: Integration tests')
    config.addinivalue_line('markers', 'live: Needs real AWS credentials and network; excluded by default')
    config.addinivalue_line('markers', 'ddb_violations_expected: the test sends a request DynamoDB would reject, on purpose')


def pytest_collection_modifyitems(config, items):
    """Tests marked `live` run only when selected with `-m live`."""
    if 'live' in (config.getoption('-m') or ''):
        return
    skip_live = pytest.mark.skip(reason='live test: run with -m live and real AWS credentials')
    for item in items:
        if 'live' in item.keywords:
            item.add_marker(skip_live)
