# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

import json
import types
from dataclasses import dataclass

import pytest

from src.catalog import default_service_codes
from src.fleet import scanner as scanner_module
from src.fleet.scanner import FleetScanner
from src.plugins import PluginRegistry
from tests.unit.fleet import fakes
from tests.unit.fleet.fakes import (HUB, SPOKE, FakeAdmission, FakeAudit, FakeBudget,
                                    FakeDeduper, FakeFactory, RecordingNotifier, RecordingSummarizer,
                                    World, quota, spoke_view)

NOTIFIER = 'module:tests.unit.fleet.fakes:RecordingNotifier'
EXPLODING = 'module:tests.unit.fleet.fakes:ExplodingNotifier'
PROVIDER = 'module:tests.unit.fleet.fakes:FakeBedrockProvider'


@dataclass(frozen=True)
class Ctx:
    correlation_id: str = 'corr-0001-scan'


@pytest.fixture(autouse=True)
def _clean_deliveries():
    RecordingNotifier.DELIVERIES.clear()
    yield
    RecordingNotifier.DELIVERIES.clear()


@pytest.fixture
def world():
    w = World()
    w.quotas[('', 'us-east-1', 'ec2')] = [
        quota('L-WARN', name='Running On-Demand vCPUs', metric='m-warn'),
        quota('L-OK', metric='m-ok'),
        quota('L-ERR', name='Elastic IPs', metric='m-err'),
    ]
    w.quotas[(SPOKE, 'us-east-1', 'lambda')] = [quota('L-SPOKE', name='Concurrent executions', metric='m-spoke')]
    w.current.update({'m-warn': [85.0], 'm-ok': [10.0], 'm-err': [96.0], 'm-spoke': [91.0]})
    return w


def build(world, *, deduper=None, budget=None, summarizer=None, plugins=(NOTIFIER,), audit=None, top_n=10):
    audit = audit or FakeAudit()
    summarizer = summarizer or RecordingSummarizer()
    scanner = FleetScanner(
        factory=FakeFactory(world), registry=PluginRegistry.from_config([{'id': p} for p in plugins]),
        deduper=deduper or FakeDeduper(), audit=audit, budget=budget or FakeBudget([True]),
        summarizer_factory=lambda: summarizer, hub_account_id=HUB, audit_top_n=top_n)
    return scanner, audit, summarizer


def run(scanner, **kwargs):
    kwargs.setdefault('service_codes', ['ec2', 'lambda'])
    return scanner.run(Ctx(), **kwargs)


def test_scan_covers_hub_and_spoke_and_returns_the_counts(world):
    scanner, audit, summarizer = build(world)

    result = run(scanner)

    assert result['accounts_scanned'] == 2 and result['regions_scanned'] == 2 and result['services'] == 2
    assert result['quotas_inspected'] == 4 and result['candidates'] == 3 and result['new_findings'] == 3
    assert result['correlation_id'] == 'corr-0001-scan' and result['errors'] == 0 and not result['truncated']
    # verify_deployment.py reads new_findings from the audited details
    assert audit.of('fleet.scan_completed')[0]['details']['new_findings'] == 3
    assert ('', 'us-east-1', 'ec2') in world.listed and (SPOKE, 'us-east-1', 'lambda') in world.listed
    # the hub is addressed as '' but reported by its real id
    [(findings, _)] = RecordingNotifier.DELIVERIES
    assert {(f.account_id, f.quota_code) for f in findings} == {(HUB, 'L-WARN'), (HUB, 'L-ERR'), (SPOKE, 'L-SPOKE')}


def test_one_model_call_per_scan_whatever_the_number_of_findings(world):
    world.quotas[('', 'us-east-1', 'ec2')] = [quota(f'L-{i}', metric=f'm-{i}') for i in range(40)]
    world.current.update({f'm-{i}': [95.0] for i in range(40)})
    scanner, audit, summarizer = build(world, budget=FakeBudget([True, True, True]))

    result = run(scanner)

    assert result['new_findings'] == 41 and len(summarizer.calls) == 1 and scanner._budget.calls == 1
    assert result['model_called'] and len(summarizer.calls[0]) == 41


def test_summary_and_findings_reach_every_notifier(world):
    scanner, _, _ = build(world, summarizer=RecordingSummarizer('Vcpu quota is the main risk.'))
    run(scanner)
    [(findings, summary)] = RecordingNotifier.DELIVERIES
    assert summary == 'Vcpu quota is the main risk.'
    assert findings[0].correlation_id == 'corr-0001-scan'
    err = next(f for f in findings if f.quota_code == 'L-ERR')
    assert (err.severity, err.region, err.service_code, err.utilization) == ('ERROR', 'us-east-1', 'ec2', 96.0)
    assert err.title == 'Amazon EC2: Elastic IPs' and 'servicequotas/home/services/ec2/quotas/L-ERR' in err.links[0]
    assert '96 of 100 count used (96.0%).' in err.summary


def test_findings_in_cooldown_are_skipped_and_counted(world):
    deduper = FakeDeduper({'L-WARN': FakeAdmission(False, 'cooldown'), 'L-SPOKE': FakeAdmission(False, 'daily_cap')})
    scanner, audit, summarizer = build(world, deduper=deduper)

    result = run(scanner)

    assert result['new_findings'] == 1 and result['skipped_cooldown'] == 1 and result['skipped_daily_cap'] == 1
    assert [f.quota_code for f in summarizer.calls[0]] == ['L-ERR']
    assert (HUB, 'us-east-1', 'ec2', 'L-ERR', 'ERROR') in deduper.calls      # key carries the account id


def test_dedupe_is_asked_most_severe_first(world):
    deduper = FakeDeduper()
    scanner, _, _ = build(world, deduper=deduper)
    run(scanner)
    assert [c[3] for c in deduper.calls] == ['L-ERR', 'L-SPOKE', 'L-WARN']


def test_nothing_new_means_no_model_call_no_notification_and_no_budget_use(world):
    deduper = FakeDeduper({c: FakeAdmission(False, 'cooldown') for c in ('L-WARN', 'L-ERR', 'L-SPOKE')})
    scanner, audit, summarizer = build(world, deduper=deduper)

    result = run(scanner)

    assert result['new_findings'] == 0 and not result['model_called'] and result['notifications'] == []
    assert summarizer.calls == [] and scanner._budget.calls == 0 and RecordingNotifier.DELIVERIES == []
    assert audit.of('fleet.finding') == [] and len(audit.of('fleet.scan_completed')) == 1


def test_exhausted_budget_still_alerts_with_a_plain_summary(world):
    scanner, audit, summarizer = build(world, budget=FakeBudget([False]))

    result = run(scanner)

    assert summarizer.calls == [] and not result['model_called']
    assert 'daily model budget used' in result['model_note']
    [(findings, summary)] = RecordingNotifier.DELIVERIES
    assert summary.startswith('3 quota finding(s) across 2 account(s), 2 at ERROR.')
    assert audit.of('fleet.scan_completed')[0]['model'] is None


def test_model_failure_does_not_lose_the_alert(world):
    scanner, audit, _ = build(world, summarizer=RecordingSummarizer(raises=TimeoutError('bedrock slow')))

    result = run(scanner)

    assert not result['model_called'] and 'model call failed (TimeoutError)' in result['model_note']
    [(_, summary)] = RecordingNotifier.DELIVERIES
    assert summary.startswith('3 quota finding(s)')


def test_a_failing_notifier_does_not_stop_the_others_and_is_reported(world):
    scanner, audit, _ = build(world, plugins=(EXPLODING, NOTIFIER))

    result = run(scanner)

    by_name = {n['notifier']: n for n in result['notifications']}
    assert by_name['exploding']['delivered'] is False and 'webhook down' in by_name['exploding']['detail']
    assert by_name['recording']['delivered'] is True and len(RecordingNotifier.DELIVERIES) == 1
    assert audit.of('fleet.scan_completed')[0]['details']['notifications'] == result['notifications']


def test_audit_records_the_scan_model_usage_and_top_findings(world):
    scanner, audit, _ = build(world, top_n=2)

    result = run(scanner)

    [done] = audit.of('fleet.scan_completed')
    assert done['outcome'] == 'success' and done['latency_ms'] == result['duration_ms']
    assert done['model'] == {'model_id': 'test-model', 'input_tokens': 120, 'output_tokens': 40,
                             'cache_read_tokens': 0, 'cache_write_tokens': 0}
    assert done['details']['new_findings'] == 3 and done['details']['accounts_scanned'] == 2
    assert 'correlation_id' not in done['details']
    findings = audit.of('fleet.finding')
    assert len(findings) == 2                                           # capped at top N, most severe first
    assert findings[0]['resource'] == {'account_id': HUB, 'region': 'us-east-1', 'service_code': 'ec2',
                                       'quota_code': 'L-ERR'}
    assert findings[0]['details']['severity'] == 'ERROR'
    json.dumps([e for _, e in audit.events])                             # everything recorded is serializable


def test_unreachable_account_is_reported_and_others_still_scanned(world):
    class AccountAccessError(Exception):
        def __init__(self):
            super().__init__('role cannot be assumed')
            self.account_id, self.reason = SPOKE, 'role cannot be assumed'

    world.quotas[(SPOKE, 'us-east-1', 'lambda')] = AccountAccessError()
    world.quotas[(SPOKE, 'us-east-1', 'ec2')] = AccountAccessError()
    scanner, audit, _ = build(world)

    result = run(scanner)

    assert result['errors'] >= 1 and result['new_findings'] == 2
    samples = audit.of('fleet.scan_completed')[0]['details']['error_samples']
    assert samples and samples[0]['account_id'] == SPOKE and 'AccountAccessError' in samples[0]['error']


def test_one_failing_service_does_not_stop_the_scan(world):
    world.quotas[('', 'us-east-1', 'ec2')] = RuntimeError('throttled')
    scanner, _, _ = build(world)
    result = run(scanner)
    assert result['errors'] == 1 and result['new_findings'] == 1          # the spoke's finding survives


def test_every_service_failing_is_an_error_outcome(world):
    world.quotas = {k: RuntimeError('boom') for k in [('', 'us-east-1', 'ec2'), (SPOKE, 'us-east-1', 'lambda')]}
    scanner, audit, _ = build(world)
    run(scanner)
    [done] = audit.of('fleet.scan_completed')
    assert done['outcome'] == 'error' and done['error'] == 'every service scan failed'


def test_disabled_accounts_are_not_scanned(world):
    world.accounts = [fakes.hub_view(), spoke_view('777788889999', status='disabled')]
    scanner, _, _ = build(world)
    assert run(scanner)['accounts_scanned'] == 1


def test_error_status_accounts_are_still_scanned_so_a_transient_failure_heals(world):
    world.accounts = [fakes.hub_view(), spoke_view(status='error')]
    scanner, _, _ = build(world)
    assert run(scanner)['accounts_scanned'] == 2 and any(k[0] == SPOKE for k in world.listed)


def test_hub_is_scanned_even_when_the_registry_listing_omits_it(world):
    world.accounts = [spoke_view()]
    scanner, _, _ = build(world)
    result = run(scanner)
    assert result['accounts_scanned'] == 2 and ('', 'us-east-1', 'ec2') in world.listed


def test_account_and_region_filters(world):
    world.accounts = [fakes.hub_view(('us-east-1', 'eu-west-1')), spoke_view(regions=('us-east-1', 'eu-west-1'))]
    scanner, _, _ = build(world)
    result = run(scanner, account_ids=[SPOKE], regions=['eu-west-1', 'ap-south-1'])
    assert result['accounts_scanned'] == 1 and result['regions_scanned'] == 1
    assert world.listed and all(k[:2] == (SPOKE, 'eu-west-1') for k in world.listed)


def test_default_service_set_is_the_catalog_defaults(world):
    scanner, _, _ = build(world)
    result = scanner.run(Ctx())
    assert result['services'] == len(default_service_codes()) >= 20
    assert {k[2] for k in world.listed} == set(default_service_codes())


def test_regions_default_to_each_accounts_registered_regions(world):
    world.accounts = [fakes.hub_view(('us-east-1',)), spoke_view(regions=('us-east-1', 'us-west-2', 'eu-west-1'))]
    scanner, _, _ = build(world)
    assert run(scanner, service_codes=['ec2'])['regions_scanned'] == 4


def test_deadline_stops_new_work_and_marks_the_scan_truncated(world):
    scanner, audit, _ = build(world)
    result = run(scanner, remaining_ms=lambda: 10_000)
    assert result['truncated'] is True and world.listed == [] and result['new_findings'] == 0


def test_dedupe_outage_stays_silent_rather_than_flooding(world):
    scanner, audit, summarizer = build(world, deduper=FakeDeduper(raises=RuntimeError('state table down')))
    result = run(scanner)
    assert result['new_findings'] == 0 and result['errors'] == 3 and summarizer.calls == []
    assert 'dedupe: RuntimeError' in audit.of('fleet.scan_completed')[0]['details']['error_samples'][0]['error']


def test_rising_usage_adds_a_time_to_limit_sentence(world):
    world.history['m-err'] = [60.0 + i * 0.5 for i in range(72)]          # +12/day, 95.5 now, limit 100
    scanner, _, _ = build(world)
    run(scanner)
    [(findings, _)] = RecordingNotifier.DELIVERIES
    summaries = {f.quota_code: f.summary for f in findings}
    assert 'reaches the limit in about 0.4 days' in summaries['L-ERR']
    assert 'current trend' not in summaries['L-WARN']                       # no history: no sentence
    assert any(c.get('ScanBy') == 'TimestampAscending' for c in world.metric_calls)


def test_flat_usage_adds_no_trend_sentence(world):
    world.history['m-err'] = [96.0] * 72
    scanner, _, _ = build(world)
    run(scanner)
    assert all('current trend' not in f.summary for f in RecordingNotifier.DELIVERIES[0][0])


def test_usage_provider_plugin_feeds_quotas_without_a_usage_metric(world):
    world.quotas[('', 'us-east-1', 'bedrock')] = [quota('L-BR', value=200000, name='Tokens per minute for Claude')]
    scanner, _, _ = build(world, plugins=(PROVIDER, NOTIFIER))
    result = run(scanner, service_codes=['bedrock'], account_ids=[HUB])
    [(findings, _)] = RecordingNotifier.DELIVERIES
    assert result['new_findings'] == 1 and findings[0].quota_code == 'L-BR' and findings[0].utilization == 95.0
    assert 'tokens/minute' in findings[0].summary


def test_prediction_failure_only_drops_the_sentence(world, monkeypatch):
    original = FakeFactory.client

    def failing(self, service, *, account_id='', region=''):
        client = original(self, service, account_id=account_id, region=region)
        if service == 'cloudwatch':
            current = client.get_metric_data

            def get_metric_data(**kwargs):
                if kwargs.get('ScanBy') == 'TimestampAscending':
                    raise RuntimeError('history unavailable')
                return current(**kwargs)

            client.get_metric_data = get_metric_data
        return client

    monkeypatch.setattr(FakeFactory, 'client', failing)
    scanner, _, _ = build(world)
    assert run(scanner)['new_findings'] == 3


def test_record_failure_writes_an_error_event(world):
    scanner, audit, _ = build(world)
    scanner.record_failure(Ctx(), KeyError('x'))
    assert audit.events[0][0] == 'fleet.scan_completed'
    assert audit.events[0][1]['outcome'] == 'error' and audit.events[0][1]['error'] == 'KeyError'


# ---------------------------------------------------------------- handler wiring

@pytest.fixture
def fake_context_module(monkeypatch):
    """Traces set/reset of the real request context (src/context.py) as the handler calls them."""
    import context as real_context

    state = {'trace': []}

    def traced_set(ctx):
        state['trace'].append(('set', ctx))
        return real_context.set_current_context(ctx)

    def traced_reset(token):
        state['trace'].append(('reset', None))
        real_context.reset_current_context(token)

    monkeypatch.setattr(scanner_module, 'set_current_context', traced_set)
    monkeypatch.setattr(scanner_module, 'reset_current_context', traced_reset)
    return state


def test_system_context_is_an_approver_level_scan_actor(fake_context_module):
    ctx = scanner_module.system_context({'correlation_id': 'abcd1234-5678'}, types.SimpleNamespace(aws_request_id='req-1'))
    assert ctx.correlation_id == 'abcd1234-5678' and ctx.request_id == 'req-1'
    assert ctx.actor.sub == 'system:fleet-scan' and ctx.actor.groups == ('quota-approvers',)


def test_system_context_replaces_an_invalid_correlation_id(fake_context_module):
    ctx = scanner_module.system_context({'correlation_id': 'bad id!'}, None)
    assert len(ctx.correlation_id) == 36 and ctx.request_id == ''


def test_scheduled_event_id_becomes_the_correlation_id(fake_context_module):
    ctx = scanner_module.system_context({'id': '5c3f9e1a-0000-4000-8000-123456789abc'}, None)
    assert ctx.correlation_id == '5c3f9e1a-0000-4000-8000-123456789abc'


def test_handler_sets_the_context_around_the_scan_and_passes_event_options(world, fake_context_module, monkeypatch):
    scanner, audit, _ = build(world)
    monkeypatch.setattr(scanner_module, 'build_scanner', lambda: scanner)
    lambda_context = types.SimpleNamespace(aws_request_id='r', get_remaining_time_in_millis=lambda: 300_000)

    result = scanner_module.handler({'service_codes': ['ec2'], 'account_ids': [HUB], 'requested_by': 'sub-123',
                                     'correlation_id': 'feedface-0001'}, lambda_context)

    assert result['correlation_id'] == 'feedface-0001' and result['accounts_scanned'] == 1
    assert [t[0] for t in fake_context_module['trace']] == ['set', 'reset']
    assert fake_context_module['trace'][0][1].actor.sub == 'system:fleet-scan'
    assert scanner._factory.contexts_seen[0].actor.sub == 'system:fleet-scan'
    assert audit.of('fleet.scan_completed')[0]['details']['requested_by'] == 'sub-123'


def test_handler_audits_and_reraises_when_the_scan_dies(world, fake_context_module, monkeypatch):
    scanner, audit, _ = build(world)
    scanner._factory.accounts_for_ctx = lambda ctx: (_ for _ in ()).throw(RuntimeError('registry down'))
    monkeypatch.setattr(scanner_module, 'build_scanner', lambda: scanner)

    with pytest.raises(RuntimeError, match='registry down'):
        scanner_module.handler({}, None)

    assert audit.of('fleet.scan_completed')[0]['outcome'] == 'error'
    assert [t[0] for t in fake_context_module['trace']] == ['set', 'reset']        # context always reset


def test_inline_budget_from_the_api_replaces_the_scheduled_scans_sixty_second_guard(world, monkeypatch):
    """A POST /fleet/scan runs with ~25 s of wall clock, far under the 60 s a scheduled scan insists on."""
    scanner, audit, _ = build(world)
    monkeypatch.setattr(scanner_module, 'build_scanner', lambda: scanner)
    lambda_context = types.SimpleNamespace(aws_request_id='r', get_remaining_time_in_millis=lambda: 25_000)

    skipped = scanner_module.handler({'service_codes': ['ec2']}, lambda_context)
    inline = scanner_module.handler({'service_codes': ['ec2'], 'max_duration_ms': 25_000}, lambda_context)

    assert skipped['truncated'] is True and skipped['quotas_inspected'] == 0
    assert inline['truncated'] is False and inline['quotas_inspected'] > 0


def test_hub_target_covers_scan_regions_from_the_real_registry(world, monkeypatch):
    from src.accounts.registry import AccountRegistry
    monkeypatch.setenv('SCAN_REGIONS', 'us-east-1,eu-west-1')
    monkeypatch.setenv('DEFAULT_REGION', 'us-west-2')
    hub = AccountRegistry().hub_view()
    world.accounts = [types.SimpleNamespace(account_id=HUB, alias=hub.alias, role_arn='', regions=hub.regions,
                                            status='active')]
    scanner, _, _ = build(world)
    result = run(scanner)
    assert result['regions_scanned'] == 2
    assert {k[1] for k in world.listed} == {'us-east-1', 'eu-west-1'}


def test_findings_nobody_received_are_released_so_the_next_scan_alerts_again(world):
    deduper = FakeDeduper()
    scanner, audit, _ = build(world, deduper=deduper, plugins=(EXPLODING,))
    result = run(scanner)
    assert result['new_findings'] == 3 and result['released_for_retry'] == 3
    assert len(deduper.released) == 3
    [done] = audit.of('fleet.scan_completed')
    assert done['outcome'] == 'error' and done['error'] == 'no notification was delivered'


def test_findings_keep_their_cooldown_when_no_notifier_is_configured(world):
    deduper = FakeDeduper()
    scanner, audit, _ = build(world, deduper=deduper, plugins=())
    result = run(scanner)
    assert result['new_findings'] == 3 and result['released_for_retry'] == 0 and not getattr(deduper, 'released', [])
    [done] = audit.of('fleet.scan_completed')
    assert done['outcome'] == 'success'          # nothing was attempted: a setup choice, not a delivery failure


def test_one_delivering_notifier_keeps_the_cooldown(world):
    deduper = FakeDeduper()
    scanner, _, _ = build(world, deduper=deduper, plugins=(EXPLODING, NOTIFIER))
    result = run(scanner)
    assert result['released_for_retry'] == 0 and not getattr(deduper, 'released', [])


def test_an_exception_after_dedupe_releases_before_the_async_retry(world, monkeypatch):
    deduper = FakeDeduper()
    scanner, _, _ = build(world, deduper=deduper)
    monkeypatch.setattr(scanner, '_summarize', lambda findings: (_ for _ in ()).throw(RuntimeError('boom')))
    with pytest.raises(RuntimeError):
        run(scanner)
    assert len(deduper.released) == 3
