# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

import json

import pytest

from src.audit import events
from src.audit.reader import AuditReader, INTERRUPTED_AFTER_SECONDS
from src.audit.writer import AuditUnavailable
from tests.unit.audit.conftest import make_ctx


def run_pipeline(writer, ctx, pipeline_id, *, accounts=('111122223333',), severity='WARNING', final='complete'):
    config = {'threshold_pct': 60.0, 'accounts': list(accounts), 'regions': ['us-east-1']}
    writer.pipeline_start(ctx, pipeline_id, config)
    writer.pipeline_step(ctx, pipeline_id, 'detect', 'start')
    writer.pipeline_step(ctx, pipeline_id, 'detect', 'end', {'quotas_found': 2, 'quotas': [{'a': 1}]}, status='complete')
    writer.pipeline_step(ctx, pipeline_id, 'report', 'start')
    writer.pipeline_step(ctx, pipeline_id, 'report', 'end', {'severity': severity}, status='complete')
    writer.pipeline_step(ctx, pipeline_id, 'META', 'end', {
        'severity': severity, 'services': ['ec2'], 'quotas_found': 2, 'accounts': list(accounts), 'regions': ['us-east-1']},
        status=final)


class TestListRuns:
    def test_newest_first_with_accounts_covered(self, writer, reader):
        alice = make_ctx('alice', correlation_id='corr-alice-1')
        run_pipeline(writer, alice, 'pipe-0001-a', accounts=('111122223333',))
        run_pipeline(writer, make_ctx('alice', correlation_id='corr-alice-2'), 'pipe-0002-b',
                     accounts=('111122223333', '444455556666'))
        runs = reader.list_runs('alice')
        assert [r['pipeline_id'] for r in runs] == ['pipe-0002-b', 'pipe-0001-a']
        assert runs[0]['accounts'] == ['111122223333', '444455556666']
        assert runs[0]['correlation_id'] == 'corr-alice-2'
        assert (runs[0]['status'], runs[0]['severity'], runs[0]['quotas_found']) == ('complete', 'WARNING', 2)
        assert runs[0]['regions'] == ['us-east-1'] and runs[0]['services'] == ['ec2']

    def test_only_the_actors_own_runs(self, writer, reader):
        run_pipeline(writer, make_ctx('alice', correlation_id='corr-alice-1'), 'pipe-0001-a')
        run_pipeline(writer, make_ctx('bob', correlation_id='corr-bob-001'), 'pipe-0002-b')
        assert [r['pipeline_id'] for r in reader.list_runs('bob')] == ['pipe-0002-b']
        assert reader.list_runs('carol') == []

    def test_failed_runs_are_listed_and_started_events_are_not(self, writer, reader):
        run_pipeline(writer, make_ctx('alice'), 'pipe-0001-a', final='failed')
        (run,) = reader.list_runs('alice')
        assert run['status'] == 'failed'

    def test_chat_events_do_not_hide_runs(self, writer, reader):
        run_pipeline(writer, make_ctx('alice', correlation_id='corr-alice-1'), 'pipe-0001-a')
        for i in range(30):
            writer.record(make_ctx('alice', correlation_id=f'corr-chat-{i:04d}'), events.CHAT_QUERY, outcome=events.SUCCESS)
        assert [r['pipeline_id'] for r in reader.list_runs('alice')] == ['pipe-0001-a']

    def test_limit_is_applied_and_clamped(self, writer, reader):
        for i in range(3):
            run_pipeline(writer, make_ctx('alice', correlation_id=f'corr-alice-{i}'), f'pipe-000{i}-a')
        assert len(reader.list_runs('alice', limit=2)) == 2
        assert len(reader.list_runs('alice', limit=0)) == 1
        assert len(reader.list_runs('alice', limit=10_000)) == 3


class TestEventsForCorrelation:
    def test_owner_sees_own_events_in_time_order(self, writer, reader):
        ctx = make_ctx('alice')
        writer.record(ctx, events.CHAT_QUERY, outcome=events.SUCCESS)
        writer.record(ctx, events.QUOTA_INCREASE_REFUSED, outcome=events.REFUSED)
        found = reader.events_for_correlation('corr-0001-aaaa', 'alice', is_approver=False)
        assert [e['action'] for e in found] == ['chat.query', 'quota.increase_refused']
        assert 'pk' not in found[0] and 'gsi1pk' not in found[0]
        json.dumps(found)  # plain JSON types only

    def test_other_users_events_are_hidden_from_non_approvers(self, writer, reader):
        writer.record(make_ctx('alice'), events.CHAT_QUERY, outcome=events.SUCCESS)
        assert reader.events_for_correlation('corr-0001-aaaa', 'mallory', is_approver=False) == []

    def test_approver_sees_everything(self, writer, reader):
        writer.record(make_ctx('alice'), events.CHAT_QUERY, outcome=events.SUCCESS)
        writer.record(make_ctx('bob'), events.CHAT_QUERY, outcome=events.SUCCESS)
        assert len(reader.events_for_correlation('corr-0001-aaaa', 'carol', is_approver=True)) == 2

    def test_unknown_correlation_id(self, reader):
        assert reader.events_for_correlation('nope-nope-nope', 'alice', False) == []


class TestGetPipeline:
    def test_merged_view_matches_the_pipeline_response_shape(self, writer, reader):
        run_pipeline(writer, make_ctx('alice', correlation_id='corr-alice-1'), 'pipe-0001-a')
        run = reader.get_pipeline('pipe-0001-a', 'alice', is_approver=False)
        assert run['pipeline_id'] == 'pipe-0001-a'
        assert run['correlation_id'] == 'corr-alice-1'
        assert run['status'] == 'complete' and run['severity'] == 'WARNING'
        assert run['accounts'] == ['111122223333'] and run['regions'] == ['us-east-1']
        assert run['steps']['detect'] == {'quotas_found': 2, 'quotas': [{'a': 1}]}
        assert run['steps']['report'] == {'severity': 'WARNING'}
        assert 'META' not in run['steps']
        assert [t['step'] for t in run['timeline']] == ['detect', 'report']
        assert all(t['status'] == 'complete' and t['ended_at'] for t in run['timeline'])
        assert run['completed_at'] and run['started_at'] < run['completed_at']
        json.dumps(run)

    def test_not_visible_to_another_user(self, writer, reader):
        run_pipeline(writer, make_ctx('alice'), 'pipe-0001-a')
        assert reader.get_pipeline('pipe-0001-a', 'mallory', is_approver=False) is None

    def test_visible_to_approver(self, writer, reader):
        run_pipeline(writer, make_ctx('alice'), 'pipe-0001-a')
        assert reader.get_pipeline('pipe-0001-a', 'carol', is_approver=True)['actor_sub'] == 'alice'

    def test_unknown_pipeline(self, reader):
        assert reader.get_pipeline('missing-pipe', 'alice', True) is None

    def test_step_without_end_record_shows_as_running(self, writer, reader):
        ctx = make_ctx('alice')
        writer.pipeline_start(ctx, 'pipe-0001-a', {})
        writer.pipeline_step(ctx, 'pipe-0001-a', 'detect', 'start')
        run = reader.get_pipeline('pipe-0001-a', 'alice', False)
        assert run['status'] == 'running'
        assert run['steps'] == {}
        assert run['timeline'][0] == {'step': 'detect', 'status': 'running', 'started_at': run['timeline'][0]['started_at'], 'ended_at': None}

    def test_run_without_end_record_becomes_interrupted(self, writer, ddb, clock):
        ctx = make_ctx('alice')
        writer.pipeline_start(ctx, 'pipe-0001-a', {})
        late = AuditReader(table_name='qs-audit-test', ddb_resource=ddb, clock=lambda: clock.now + INTERRUPTED_AFTER_SECONDS + 5)
        assert late.get_pipeline('pipe-0001-a', 'alice', False)['status'] == 'interrupted'

    def test_crashed_step_is_reported_as_failed(self, writer, reader):
        ctx = make_ctx('alice')
        writer.pipeline_start(ctx, 'pipe-0001-a', {})
        writer.pipeline_step(ctx, 'pipe-0001-a', 'predict', 'start')
        writer.pipeline_step(ctx, 'pipe-0001-a', 'predict', 'end', {'error': 'KeyError'}, status='failed')
        writer.pipeline_step(ctx, 'pipe-0001-a', 'META', 'end', {'error': 'KeyError'}, status='failed')
        run = reader.get_pipeline('pipe-0001-a', 'alice', False)
        assert run['status'] == 'failed'
        assert run['timeline'][0]['status'] == 'failed'
        assert run['steps']['predict'] == {'error': 'KeyError'}

    def test_unparseable_legacy_step_data(self, writer, reader, table):
        ctx = make_ctx('alice')
        writer.pipeline_start(ctx, 'pipe-0001-a', {})
        table.put_item(Item={'pk': 'PIPELINE#pipe-0001-a', 'sk': 'STEP#detect', 'status': 'complete',
                             'started_at': '2026-01-01T00:00:00.000000Z', 'data': '{"cut off'})
        assert reader.get_pipeline('pipe-0001-a', 'alice', False)['steps']['detect'] == {'error': 'unreadable_step_data'}


def test_unconfigured_table_raises(monkeypatch):
    monkeypatch.delenv('AUDIT_TABLE', raising=False)
    with pytest.raises(AuditUnavailable):
        AuditReader().list_runs('alice')
