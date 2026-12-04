# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""deps: the model ids come from the environment as configured; cache clearing reaches the new packages."""

import sys
import types

import pytest

import accounts
from agent.model_config import ModelConfigError
from api import deps


def test_the_chat_model_id_is_read_from_the_environment_each_time(monkeypatch):
    assert deps.chat_model_id() == 'global.anthropic.claude-sonnet-4-6'
    monkeypatch.setenv('MODEL_ID', ' eu.anthropic.claude-sonnet-4-6 ')
    assert deps.chat_model_id() == 'eu.anthropic.claude-sonnet-4-6'


def test_an_unset_or_malformed_chat_model_id_raises_and_is_not_cached(monkeypatch):
    monkeypatch.delenv('MODEL_ID')
    for _ in range(2):
        with pytest.raises(ModelConfigError) as caught:
            deps.chat_model_id()
        assert caught.value.reason == 'not_configured'
    monkeypatch.setenv('MODEL_ID', 'ok.model-v1')
    assert deps.chat_model_id() == 'ok.model-v1'
    monkeypatch.setenv('MODEL_ID', 'bad id')
    with pytest.raises(ModelConfigError) as caught:
        deps.chat_model_id()
    assert caught.value.reason == 'invalid_model_id'


def test_the_proactive_model_is_the_override_else_the_chat_model(monkeypatch):
    assert deps.proactive_model_id() == 'global.anthropic.claude-sonnet-4-6'
    monkeypatch.setenv('PROACTIVE_MODEL_ID', 'us.anthropic.claude-haiku-4-5-20251001-v1:0')
    assert deps.proactive_model_id() == 'us.anthropic.claude-haiku-4-5-20251001-v1:0'
    monkeypatch.setenv('PROACTIVE_MODEL_ID', 'two words')
    with pytest.raises(ModelConfigError):
        deps.proactive_model_id()


def test_no_model_id_is_substituted_for_an_unlisted_one(monkeypatch):
    monkeypatch.setenv('MODEL_ID', 'brand.new-model-v9')
    assert deps.chat_model_id() == 'brand.new-model-v9' == deps.proactive_model_id()


def test_the_agent_config_carries_the_configured_id_unchanged(monkeypatch):
    seen = []

    class FakeAgent:
        def __init__(self, config, session_store=None):
            seen.append(config)

    monkeypatch.setattr(deps, 'QuotaIntelligenceAgent', FakeAgent)
    deps.clear_caches()
    deps.agent('brand.new-model-v9', with_sessions=False)
    assert seen[0].model_id == 'brand.new-model-v9'
    deps.clear_caches()


def test_clear_caches_calls_the_cache_clearing_of_the_accounts_and_workloads_packages(monkeypatch):
    import workloads
    calls = []
    monkeypatch.setattr(accounts, 'clear_caches', lambda: calls.append('accounts'), raising=False)
    monkeypatch.setattr(workloads, 'clear_caches', lambda: calls.append('workloads'), raising=False)

    deps.clear_caches()

    assert calls == ['accounts', 'workloads']


def test_clear_caches_works_while_a_package_has_no_cache_clearing_yet(monkeypatch):
    import workloads
    monkeypatch.delattr(accounts, 'clear_caches', raising=False)
    monkeypatch.delattr(workloads, 'clear_caches', raising=False)

    deps.clear_caches()


def test_the_workload_and_snapshot_stores_are_built_once_lazily_and_cleared(monkeypatch):
    built = []

    class Store:
        def __init__(self):
            built.append(self)

    for module, cls in (('workloads.store', 'WorkloadStore'), ('workloads.snapshot', 'SnapshotStore')):
        fake = types.ModuleType(module)
        setattr(fake, cls, Store)
        monkeypatch.setitem(sys.modules, module, fake)
    deps.clear_caches()

    first = deps.workload_store()
    assert deps.workload_store() is first and len(built) == 1
    snapshots = deps.snapshot_store()
    assert deps.snapshot_store() is snapshots and snapshots is not first and len(built) == 2

    deps.clear_caches()
    assert deps.workload_store() is not first
    deps.clear_caches()
