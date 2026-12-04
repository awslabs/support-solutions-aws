# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

import json
from decimal import Decimal
from unittest.mock import MagicMock

import pytest
from botocore.exceptions import ClientError

from src.audit import events
from src.audit import writer as writer_module
from src.audit.writer import AuditUnavailable, AuditWriter
from tests.unit.audit.conftest import TABLE_NAME, make_ctx


def items_for(table, pk):
    return table.query(KeyConditionExpression='pk = :p', ExpressionAttributeValues={':p': pk})['Items']


class TestRecord:
    def test_writes_an_event_and_returns_its_id(self, writer, table):
        ctx = make_ctx()
        event_id = writer.record(ctx, events.CHAT_QUERY, outcome=events.SUCCESS,
                                 resource={'session_id': 's'}, prompt='hello', response='world', latency_ms=42)
        (item,) = items_for(table, 'REQ#corr-0001-aaaa')
        assert item['event_id'] == event_id
        assert (item['action'], item['outcome'], item['actor_sub']) == ('chat.query', 'success', 'user-1')
        assert item['prompt_len'] == 5 and item['latency_ms'] == 42
        assert 'hello' not in json.dumps(item, default=str)

    def test_float_details_are_stored(self, writer, table):
        writer.record(make_ctx(), events.QUOTA_INCREASE_REQUESTED, outcome=events.SUCCESS,
                      details={'desired_value': 250.5, 'current_limit': 100.0})
        (item,) = items_for(table, 'REQ#corr-0001-aaaa')
        assert item['details']['desired_value'] == Decimal('250.5')

    def test_each_event_is_a_separate_item(self, writer, table):
        for _ in range(3):
            writer.record(make_ctx(), events.CHAT_QUERY, outcome=events.SUCCESS)
        assert len(items_for(table, 'REQ#corr-0001-aaaa')) == 3

    def test_ttl_follows_audit_ttl_days(self, writer, table, monkeypatch):
        monkeypatch.setenv('AUDIT_TTL_DAYS', '10')
        writer.record(make_ctx(), events.CHAT_QUERY, outcome=events.SUCCESS)
        (item,) = items_for(table, 'REQ#corr-0001-aaaa')
        assert item['ttl'] == 1_790_000_001 + 10 * 86400

    def test_prompt_prefix_only_when_configured(self, writer, table, monkeypatch):
        monkeypatch.setenv('AUDIT_STORE_PROMPT_PREFIX', '10')
        writer.record(make_ctx(), events.CHAT_QUERY, outcome=events.SUCCESS, prompt='mail a@b.io now please')
        (item,) = items_for(table, 'REQ#corr-0001-aaaa')
        assert item['prompt_prefix'] == 'mail [REDA'

    def test_prompt_prefix_is_capped_at_200(self, writer, table, monkeypatch):
        monkeypatch.setenv('AUDIT_STORE_PROMPT_PREFIX', '5000')
        writer.record(make_ctx(), events.CHAT_QUERY, outcome=events.SUCCESS, prompt='a b ' * 400)
        (item,) = items_for(table, 'REQ#corr-0001-aaaa')
        assert len(item['prompt_prefix']) == 200

    def test_invalid_prefix_setting_means_none(self, writer, table, monkeypatch):
        monkeypatch.setenv('AUDIT_STORE_PROMPT_PREFIX', 'lots')
        writer.record(make_ctx(), events.CHAT_QUERY, outcome=events.SUCCESS, prompt='hello')
        (item,) = items_for(table, 'REQ#corr-0001-aaaa')
        assert 'prompt_prefix' not in item

    def test_no_update_or_delete_calls_are_ever_made(self):
        table = MagicMock()
        ddb = MagicMock()
        ddb.Table.return_value = table
        writer = AuditWriter(table_name='t', ddb_resource=ddb)
        writer.record(make_ctx(), events.CHAT_QUERY, outcome=events.SUCCESS)
        writer.pipeline_start(make_ctx(), 'p-1', {})
        writer.pipeline_step(make_ctx(), 'p-1', 'detect', 'start')
        writer.pipeline_step(make_ctx(), 'p-1', 'detect', 'end', {'a': 1})
        assert table.put_item.call_count == 5
        assert not table.update_item.called and not table.delete_item.called and not table.batch_writer.called
        for call in table.put_item.call_args_list:
            assert call.kwargs['ConditionExpression'] == 'attribute_not_exists(pk) AND attribute_not_exists(sk)'


class TestFailureHandling:
    def failing_writer(self, code='ProvisionedThroughputExceededException'):
        table = MagicMock()
        table.put_item.side_effect = ClientError({'Error': {'Code': code, 'Message': 'secret prompt text'}}, 'PutItem')
        ddb = MagicMock()
        ddb.Table.return_value = table
        return AuditWriter(table_name='t', ddb_resource=ddb)

    def test_default_mode_swallows_the_error_and_reports_it(self, capsys, caplog):
        event_id = self.failing_writer().record(make_ctx(), events.CHAT_QUERY, outcome=events.SUCCESS, prompt='secret prompt text')
        assert event_id
        out = capsys.readouterr().out
        assert json.loads(out.strip())['AuditWriteFailed'] == 1
        assert 'ProvisionedThroughputExceededException' in caplog.text
        assert 'secret prompt text' not in caplog.text and 'secret prompt text' not in out

    def test_fail_closed_env_raises(self, monkeypatch):
        monkeypatch.setenv('AUDIT_FAIL_CLOSED', 'true')
        with pytest.raises(AuditUnavailable):
            self.failing_writer().record(make_ctx(), events.QUOTA_INCREASE_REQUESTED, outcome=events.SUCCESS)

    def test_fail_closed_argument_overrides_env(self, monkeypatch):
        monkeypatch.setenv('AUDIT_FAIL_CLOSED', 'false')
        with pytest.raises(AuditUnavailable):
            self.failing_writer().record(make_ctx(), events.QUOTA_INCREASE_REQUESTED, outcome=events.SUCCESS, fail_closed=True)
        monkeypatch.setenv('AUDIT_FAIL_CLOSED', 'true')
        self.failing_writer().record(make_ctx(), events.CHAT_QUERY, outcome=events.SUCCESS, fail_closed=False)

    def test_unconfigured_table_counts_as_a_failure(self, capsys, monkeypatch):
        monkeypatch.delenv('AUDIT_TABLE', raising=False)
        AuditWriter().record(make_ctx(), events.CHAT_QUERY, outcome=events.SUCCESS)
        assert 'AuditWriteFailed' in capsys.readouterr().out
        with pytest.raises(AuditUnavailable):
            AuditWriter().record(make_ctx(), events.CHAT_QUERY, outcome=events.SUCCESS, fail_closed=True)

    def test_unbuildable_event_is_a_failure_not_a_crash(self, capsys):
        AuditWriter(table_name='t', ddb_resource=MagicMock()).record(object(), events.CHAT_QUERY, outcome=events.SUCCESS)
        assert 'AuditWriteFailed' in capsys.readouterr().out

    def test_pipeline_calls_never_raise_even_when_fail_closed(self, monkeypatch):
        monkeypatch.setenv('AUDIT_FAIL_CLOSED', 'true')
        writer = self.failing_writer()
        writer.pipeline_step(make_ctx(), 'p-1', 'detect', 'start')
        writer.pipeline_step(make_ctx(), 'p-1', 'detect', 'end', {})

    def test_existing_record_is_never_overwritten(self, ddb, table, monkeypatch, capsys):
        monkeypatch.setattr(writer_module.uuid, 'uuid4', lambda: 'fixed-id')
        same_instant = AuditWriter(table_name=TABLE_NAME, ddb_resource=ddb, clock=lambda: 1_790_000_001.0)
        same_instant.record(make_ctx(), events.CHAT_QUERY, outcome=events.SUCCESS)
        same_instant.record(make_ctx(), events.CHAT_QUERY, outcome=events.ERROR)
        assert [i['outcome'] for i in items_for(table, 'REQ#corr-0001-aaaa')] == ['success']
        assert 'AuditWriteFailed' in capsys.readouterr().out


class TestPipelineRecords:
    def test_start_writes_meta_and_the_started_event(self, writer, table):
        ctx = make_ctx()
        writer.pipeline_start(ctx, 'p-1', {'threshold_pct': 60.0, 'accounts': ['111122223333'], 'regions': ['us-east-1']})
        (meta,) = items_for(table, 'PIPELINE#p-1')
        assert meta['sk'] == 'START#META'
        assert (meta['actor_sub'], meta['correlation_id'], meta['source_ip']) == ('user-1', 'corr-0001-aaaa', '203.0.113.9')
        assert meta['config']['threshold_pct'] == Decimal('60.0')
        (event,) = items_for(table, 'REQ#corr-0001-aaaa')
        assert event['action'] == 'pipeline.started'
        assert event['resource']['pipeline_id'] == 'p-1'
        assert event['resource']['account_id'] == '111122223333'

    def test_start_record_is_immutable(self, writer, table, capsys):
        ctx = make_ctx()
        writer.pipeline_start(ctx, 'p-1', {'a': 1})
        original = items_for(table, 'PIPELINE#p-1')[0]
        writer.pipeline_start(ctx, 'p-1', {'a': 2})
        assert items_for(table, 'PIPELINE#p-1')[0] == original
        assert 'AuditWriteFailed' in capsys.readouterr().out

    def test_step_start_and_end_are_separate_items(self, writer, table):
        ctx = make_ctx()
        writer.pipeline_step(ctx, 'p-1', 'detect', 'start')
        writer.pipeline_step(ctx, 'p-1', 'detect', 'end', {'quotas': [1, 2], 'severity': 'WARNING'}, status='complete')
        by_sk = {i['sk']: i for i in items_for(table, 'PIPELINE#p-1')}
        assert set(by_sk) == {'START#detect', 'STEP#detect'}
        end = by_sk['STEP#detect']
        assert json.loads(end['data']) == {'quotas': [1, 2], 'severity': 'WARNING'}
        assert end['status'] == 'complete' and end['severity'] == 'WARNING'
        assert end['started_at'] == by_sk['START#detect']['started_at'] and end['ended_at'] > end['started_at']
        assert end['data_truncated'] is False

    def test_failed_status_is_kept_and_unknown_status_means_complete(self, writer, table):
        writer.pipeline_step(make_ctx(), 'p-1', 'predict', 'end', {'error': 'Boom'}, status='failed')
        writer.pipeline_step(make_ctx(), 'p-1', 'diagnose', 'end', {}, status='weird')
        by_sk = {i['sk']: i for i in items_for(table, 'PIPELINE#p-1')}
        assert by_sk['STEP#predict']['status'] == 'failed'
        assert by_sk['STEP#diagnose']['status'] == 'complete'

    def test_oversized_step_data_is_truncated_to_valid_json(self, writer, table):
        payload = {'quotas': [{'name': 'q' * 200, 'n': i} for i in range(3000)]}
        writer.pipeline_step(make_ctx(), 'p-1', 'detect', 'end', payload)
        (item,) = items_for(table, 'PIPELINE#p-1')
        parsed = json.loads(item['data'])
        assert len(item['data'].encode()) <= events.MAX_STEP_DATA_BYTES
        assert item['data_truncated'] is True
        assert parsed['_truncated']['quotas']['total'] == 3000

    def test_no_item_is_updated_twice(self, writer, table):
        ctx = make_ctx()
        writer.pipeline_step(ctx, 'p-1', 'detect', 'start')
        writer.pipeline_step(ctx, 'p-1', 'detect', 'end', {'a': 1})
        writer.pipeline_step(ctx, 'p-1', 'detect', 'end', {'a': 2})
        assert json.loads(next(i for i in items_for(table, 'PIPELINE#p-1') if i['sk'] == 'STEP#detect')['data']) == {'a': 1}

    def test_meta_end_emits_completed_event_with_run_details(self, writer, table):
        ctx = make_ctx()
        writer.pipeline_start(ctx, 'p-1', {'accounts': ['111122223333'], 'regions': ['us-east-1']})
        writer.pipeline_step(ctx, 'p-1', 'META', 'end', {
            'severity': 'CRITICAL', 'services': ['ec2'], 'quotas_found': 3,
            'accounts': ['111122223333'], 'regions': ['us-east-1']}, status='complete')
        completed = [e for e in items_for(table, 'REQ#corr-0001-aaaa') if e['action'] == 'pipeline.completed']
        (event,) = completed
        assert event['outcome'] == 'success'
        assert event['details']['severity'] == 'CRITICAL'
        assert event['details']['quotas_found'] == 3
        assert event['details']['accounts'] == ['111122223333']
        assert event['details']['ended_at'] >= event['details']['started_at']

    @pytest.mark.parametrize('status', ['failed', 'timeout'])
    def test_meta_end_emits_failed_event(self, writer, table, status):
        writer.pipeline_step(make_ctx(), 'p-1', 'META', 'end', {'error': 'Boom'}, status=status)
        (event,) = [e for e in items_for(table, 'REQ#corr-0001-aaaa')]
        assert event['action'] == 'pipeline.failed' and event['outcome'] == 'error'
        assert event['details']['status'] == status

    def test_unknown_phase_is_rejected(self, writer):
        with pytest.raises(ValueError):
            writer.pipeline_step(make_ctx(), 'p-1', 'detect', 'middle')

    def test_multiple_accounts_are_joined_in_the_resource(self, writer, table):
        writer.pipeline_start(make_ctx(), 'p-1', {'accounts': ['111122223333', '444455556666'], 'regions': ['us-east-1', 'eu-west-1']})
        (event,) = items_for(table, 'REQ#corr-0001-aaaa')
        assert event['resource']['account_id'] == '111122223333,444455556666'
        assert event['resource']['region'] == 'us-east-1,eu-west-1'
