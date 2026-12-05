# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

import json
import sys
import textwrap

import pytest

from src.plugins import Finding, NotifyResult, PluginRegistry, UsageSample
from src.plugins.registry import HEALTH_TTL_SECONDS


def _finding(**overrides):
    values = dict(severity='WARN', title='EC2 vCPUs', summary='s', account_id='111122223333',
                  region='us-east-1', service_code='ec2', quota_code='L-1216C47A', utilization=85.0,
                  correlation_id='corr-0001')
    values.update(overrides)
    return Finding(**values)


@pytest.fixture
def plugin_module(tmp_path, monkeypatch):
    """Write an importable module with the given source and return its dotted name."""
    monkeypatch.syspath_prepend(str(tmp_path))
    created = []

    def make(name, source):
        (tmp_path / f'{name}.py').write_text(textwrap.dedent(source), encoding='utf-8')
        created.append(name)
        return name

    yield make
    for name in created:
        sys.modules.pop(name, None)


GOOD_NOTIFIER = '''
    from src.plugins import NotifyResult

    class Echo:
        id = 'echo'
        name = 'echo'
        version = '2.1.0'
        kind = 'notifier'
        required_iam = []

        def __init__(self, settings):
            self.prefix = settings.get('prefix', '')

        def healthcheck(self):
            return None

        def notify(self, findings, summary):
            return NotifyResult('echo', True, self.prefix + summary)
'''


def test_unset_env_gives_empty_registry(monkeypatch):
    monkeypatch.delenv('QS_PLUGINS', raising=False)
    registry = PluginRegistry.from_env()
    assert registry.status() == []
    assert registry.usage_providers() == [] and registry.notifiers() == [] and registry.tool_functions() == []


def test_invalid_json_is_reported_not_fatal(monkeypatch):
    monkeypatch.setenv('QS_PLUGINS', '{not json')
    status = PluginRegistry.from_env().status()
    assert len(status) == 1 and status[0]['id'] == 'QS_PLUGINS' and status[0]['healthy'] is False
    assert 'valid JSON' in status[0]['error']


def test_non_list_config_is_reported(monkeypatch):
    monkeypatch.setenv('QS_PLUGINS', json.dumps({'id': 'bedrock_usage'}))
    assert 'must be a JSON list' in PluginRegistry.from_env().status()[0]['error']


def test_builtins_load_from_env_and_report_status(monkeypatch):
    monkeypatch.setenv('QS_PLUGINS', json.dumps([
        {'id': 'bedrock_usage'}, {'id': 'trusted_advisor'},
        {'id': 'sns_notifier', 'settings': {'topic_arn': 'arn:aws:sns:us-east-1:111122223333:alerts'}},
        {'id': 'eventbridge_notifier'},
    ]))
    registry = PluginRegistry.from_env()
    rows = {r['id']: r for r in registry.status()}
    assert set(rows) == {'bedrock_usage', 'trusted_advisor', 'sns_notifier', 'eventbridge_notifier'}
    assert all(r['healthy'] and r['enabled'] and r['version'] for r in rows.values())
    assert [p.name for p in registry.usage_providers()] == ['bedrock_usage']
    assert sorted(n.name for n in registry.notifiers()) == ['eventbridge_notifier', 'sns_notifier']
    assert [f.__name__ for f in registry.tool_functions()] == ['trusted_advisor_service_limits']


def test_disabled_plugin_is_not_loaded_but_listed(monkeypatch):
    monkeypatch.setenv('QS_PLUGINS', json.dumps([
        {'id': 'slack_notifier', 'enabled': False, 'settings': {'webhook_param': '/qs/slack'}}]))
    registry = PluginRegistry.from_env()
    assert registry.notifiers() == []
    assert registry.status() == [{'id': 'slack_notifier', 'version': '', 'kind': '', 'enabled': False,
                                  'healthy': None, 'error': ''}]


@pytest.mark.parametrize('entry', [
    'bedrock_usage', {'enabled': True}, {'id': ''}, {'id': 'bedrock_usage', 'enabled': 'yes'},
    {'id': 'bedrock_usage', 'settings': []},
])
def test_invalid_entries_are_skipped_and_reported(entry):
    registry = PluginRegistry.from_config([entry, {'id': 'bedrock_usage'}])
    ids = [r['id'] for r in registry.status()]
    assert ids.count('QS_PLUGINS') == 1 and ids.count('bedrock_usage') == 1
    assert len(registry.usage_providers()) == 1


@pytest.mark.parametrize('spec, fragment', [
    ('nope', 'unknown built-in'),
    ('../etc/passwd', 'unknown built-in'),
    ('module:only_two', 'expected module'),
    ('module:bad path:Cls', 'expected module'),
    ('module:os:Bad-Name', 'expected module'),
    ('module:not_a_real_module_xyz:Cls', 'No module named'),
])
def test_unloadable_specs_are_reported(spec, fragment):
    row = PluginRegistry.from_config([{'id': spec}]).status()[0]
    assert row['healthy'] is False and fragment in row['error'] and row['id'] == spec


def test_third_party_plugin_loaded_by_module_path(plugin_module):
    name = plugin_module('qs_third_party_echo', GOOD_NOTIFIER)
    registry = PluginRegistry.from_config([{'id': f'module:{name}:Echo', 'settings': {'prefix': '>> '}}])
    [notifier] = registry.notifiers()
    result = notifier.notify([_finding()], 'hello')
    assert result == NotifyResult('echo', True, '>> hello')
    row = registry.status()[0]
    assert (row['id'], row['version'], row['kind'], row['healthy']) == ('echo', '2.1.0', 'notifier', True)


def test_third_party_usage_provider_and_tool_plugins(plugin_module):
    name = plugin_module('qs_third_party_multi', '''
        from src.plugins import UsageSample

        class Usage:
            id = 'usage_x'; name = 'usage_x'; version = '1'; kind = 'usage_provider'; required_iam = []
            def __init__(self, settings): pass
            def healthcheck(self): pass
            def supports(self, service_code, quota): return service_code == 'x'
            def get_usage(self, factory, *, account_id, region, service_code, quota):
                return UsageSample(7.0, 'count', 60, 'usage_x')

        class Tools:
            id = 'tools_x'; name = 'tools_x'; version = '1'; kind = 'tool'; required_iam = []
            def __init__(self, settings): pass
            def healthcheck(self): pass
            def tools(self):
                def hello(): return 'hi'
                return [hello]
    ''')
    registry = PluginRegistry.from_config([{'id': f'module:{name}:Usage'}, {'id': f'module:{name}:Tools'}])
    [provider] = registry.usage_providers()
    assert provider.supports('x', {}) and not provider.supports('y', {})
    sample = provider.get_usage(None, account_id='1', region='r', service_code='x', quota={})
    assert sample == UsageSample(7.0, 'count', 60, 'usage_x')
    assert [f() for f in registry.tool_functions()] == ['hi']


def test_failure_at_import_is_isolated(plugin_module):
    good = plugin_module('qs_ok_plugin', GOOD_NOTIFIER)
    bad = plugin_module('qs_import_boom', 'raise RuntimeError("boom at import")\n')
    registry = PluginRegistry.from_config([
        {'id': f'module:{bad}:Whatever'}, {'id': f'module:{good}:Echo'}, {'id': 'bedrock_usage'}])
    rows = {r['id']: r for r in registry.status()}
    assert rows[f'module:{bad}:Whatever']['healthy'] is False
    assert 'boom at import' in rows[f'module:{bad}:Whatever']['error']
    assert rows['echo']['healthy'] and rows['bedrock_usage']['healthy']
    assert len(registry.notifiers()) == 1 and len(registry.usage_providers()) == 1


def test_failure_in_constructor_is_isolated(plugin_module):
    name = plugin_module('qs_ctor_boom', '''
        class P:
            id = 'p'; version = '1'; kind = 'notifier'; required_iam = []
            def __init__(self, settings): raise ValueError("bad settings")
            def healthcheck(self): pass
            def notify(self, f, s): pass
    ''')
    registry = PluginRegistry.from_config([{'id': f'module:{name}:P'}, {'id': 'bedrock_usage'}])
    assert 'bad settings' in registry.status()[0]['error']
    assert len(registry.usage_providers()) == 1


@pytest.mark.parametrize('body, fragment', [
    ("id = 'p'; version = '1'; kind = 'weird'; required_iam = []\n"
     "    def healthcheck(self): pass", 'kind must be one of'),
    ("id = 'p'; version = '1'; kind = 'notifier'; required_iam = []\n"
     "    def healthcheck(self): pass", 'must implement notify'),
    ("id = 'p'; version = '1'; kind = 'notifier'\n"
     "    def healthcheck(self): pass\n    def notify(self, f, s): pass", 'required_iam'),
    ("version = '1'; kind = 'notifier'; required_iam = []\n"
     "    def healthcheck(self): pass\n    def notify(self, f, s): pass", 'non-empty string "id"'),
    ("id = 'p'; version = '1'; kind = 'notifier'; required_iam = []\n"
     "    def notify(self, f, s): pass", 'must implement healthcheck'),
])
def test_invalid_plugin_shape_is_rejected(plugin_module, body, fragment):
    name = plugin_module('qs_bad_shape', f'class P:\n    {body}\n    def __init__(self, settings): pass\n')
    row = PluginRegistry.from_config([{'id': f'module:{name}:P'}]).status()[0]
    assert row['healthy'] is False and fragment in row['error']


def test_failure_in_healthcheck_shows_in_status_but_does_not_break_others(plugin_module):
    name = plugin_module('qs_health_boom', '''
        class P:
            id = 'sick'; version = '1'; kind = 'notifier'; required_iam = []
            def __init__(self, settings): pass
            def healthcheck(self): raise ConnectionError("param store unreachable")
            def notify(self, f, s): return None
    ''')
    registry = PluginRegistry.from_config([{'id': f'module:{name}:P'}, {'id': 'bedrock_usage'}])
    rows = {r['id']: r for r in registry.status()}
    assert rows['sick']['healthy'] is False and 'param store unreachable' in rows['sick']['error']
    assert rows['bedrock_usage']['healthy'] is True


def test_health_is_cached_for_the_ttl_then_rechecked(plugin_module):
    name = plugin_module('qs_health_flip', '''
        class P:
            id = 'flip'; version = '1'; kind = 'notifier'; required_iam = []
            calls = 0
            def __init__(self, settings): pass
            def healthcheck(self):
                P.calls += 1
                if P.calls > 1: raise RuntimeError("went down")
            def notify(self, f, s): pass
    ''')
    now = [1000.0]
    registry = PluginRegistry.from_config([{'id': f'module:{name}:P'}], clock=lambda: now[0])
    assert registry.status()[0]['healthy'] is True      # load-time check only, then cached
    now[0] += HEALTH_TTL_SECONDS - 1
    assert registry.status()[0]['healthy'] is True
    now[0] += 2
    assert registry.status()[0]['healthy'] is False


def test_failure_at_notify_is_contained_and_visible(plugin_module):
    boom = plugin_module('qs_notify_boom', '''
        class P:
            id = 'boomer'; version = '1'; kind = 'notifier'; required_iam = []
            def __init__(self, settings): pass
            def healthcheck(self): pass
            def notify(self, f, s): raise TimeoutError("webhook timed out")
    ''')
    good = plugin_module('qs_notify_ok', GOOD_NOTIFIER)
    registry = PluginRegistry.from_config([{'id': f'module:{boom}:P'}, {'id': f'module:{good}:Echo'}])
    results = [n.notify([_finding()], 'sum') for n in registry.notifiers()]
    assert results[0].delivered is False and 'webhook timed out' in results[0].detail
    assert results[1].delivered is True
    rows = {r['id']: r for r in registry.status()}
    assert rows['boomer']['healthy'] is False and 'webhook timed out' in rows['boomer']['error']
    assert rows['echo']['healthy'] is True


def test_notify_returning_wrong_type_is_an_undelivered_result(plugin_module):
    name = plugin_module('qs_notify_wrong', '''
        class P:
            id = 'wrong'; version = '1'; kind = 'notifier'; required_iam = []
            def __init__(self, settings): pass
            def healthcheck(self): pass
            def notify(self, f, s): return "sent"
    ''')
    [notifier] = PluginRegistry.from_config([{'id': f'module:{name}:P'}]).notifiers()
    result = notifier.notify([_finding()], 's')
    assert result.delivered is False and 'expected NotifyResult' in result.detail


def test_failures_in_usage_provider_are_contained(plugin_module):
    name = plugin_module('qs_usage_boom', '''
        class P:
            id = 'usage_boom'; name = 'usage_boom'; version = '1'; kind = 'usage_provider'; required_iam = []
            def __init__(self, settings): pass
            def healthcheck(self): pass
            def supports(self, service_code, quota): raise KeyError("quota")
            def get_usage(self, factory, **kw): raise RuntimeError("cloudwatch down")
    ''')
    registry = PluginRegistry.from_config([{'id': f'module:{name}:P'}])
    [provider] = registry.usage_providers()
    assert provider.supports('x', {}) is False
    assert provider.get_usage(None, account_id='', region='', service_code='x', quota={}) is None
    row = registry.status()[0]
    assert row['healthy'] is False and 'cloudwatch down' in row['error']


def test_runtime_error_clears_after_a_successful_call(plugin_module):
    name = plugin_module('qs_usage_flaky', '''
        from src.plugins import UsageSample
        class P:
            id = 'flaky'; name = 'flaky'; version = '1'; kind = 'usage_provider'; required_iam = []
            fail = True
            def __init__(self, settings): pass
            def healthcheck(self): pass
            def supports(self, service_code, quota): return True
            def get_usage(self, factory, **kw):
                if P.fail:
                    P.fail = False
                    raise RuntimeError("once")
                return UsageSample(1.0, 'u', 60, 'flaky')
    ''')
    registry = PluginRegistry.from_config([{'id': f'module:{name}:P'}])
    [provider] = registry.usage_providers()
    assert provider.get_usage(None, account_id='', region='', service_code='x', quota={}) is None
    assert registry.status()[0]['healthy'] is False
    assert provider.get_usage(None, account_id='', region='', service_code='x', quota={}) is not None
    assert registry.status()[0]['healthy'] is True


def test_failure_in_tools_is_contained(plugin_module):
    name = plugin_module('qs_tools_boom', '''
        class P:
            id = 'tools_boom'; version = '1'; kind = 'tool'; required_iam = []
            def __init__(self, settings): pass
            def healthcheck(self): pass
            def tools(self): raise RuntimeError("cannot build tools")
    ''')
    registry = PluginRegistry.from_config([{'id': f'module:{name}:P'}, {'id': 'trusted_advisor'}])
    assert [f.__name__ for f in registry.tool_functions()] == ['trusted_advisor_service_limits']
    assert 'cannot build tools' in {r['id']: r for r in registry.status()}['tools_boom']['error']


def test_tools_returning_non_callables_are_rejected(plugin_module):
    name = plugin_module('qs_tools_bad', '''
        class P:
            id = 'tools_bad'; version = '1'; kind = 'tool'; required_iam = []
            def __init__(self, settings): pass
            def healthcheck(self): pass
            def tools(self): return ["not callable"]
    ''')
    registry = PluginRegistry.from_config([{'id': f'module:{name}:P'}])
    assert registry.tool_functions() == []
    assert 'callables' in registry.status()[0]['error']


def test_duplicate_plugin_ids_keep_the_first(plugin_module):
    name = plugin_module('qs_dupe', GOOD_NOTIFIER)
    registry = PluginRegistry.from_config([{'id': f'module:{name}:Echo'}, {'id': f'module:{name}:Echo'}])
    rows = registry.status()
    assert len(registry.notifiers()) == 1
    assert rows[0]['healthy'] is True and 'duplicate' in rows[1]['error']


def test_required_iam_collects_active_plugins_only(monkeypatch):
    registry = PluginRegistry.from_config([
        {'id': 'bedrock_usage'}, {'id': 'trusted_advisor'},
        {'id': 'slack_notifier', 'enabled': False, 'settings': {'webhook_param': '/qs/slack'}}])
    actions = {a for s in registry.required_iam() for a in s['Action']}
    assert 'cloudwatch:GetMetricData' in actions and 'support:DescribeTrustedAdvisorChecks' in actions
    assert not any(a.startswith('ssm:') for a in actions)
