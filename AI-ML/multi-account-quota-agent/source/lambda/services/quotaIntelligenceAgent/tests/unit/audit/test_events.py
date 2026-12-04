# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

import json
from decimal import Decimal

from src.audit import events
from tests.unit.audit.conftest import make_ctx


def build(**kwargs):
    defaults = dict(event_id='evt-1', epoch=1_790_000_000.123456, ttl_days=400)
    defaults.update(kwargs)
    return events.build_event(make_ctx(), events.CHAT_QUERY, events.SUCCESS, **defaults)


class TestKeys:
    def test_primary_and_index_keys(self):
        item = build()
        assert item['pk'] == 'REQ#corr-0001-aaaa'
        assert item['sk'] == 'EVT#2026-09-21T14:13:20.123456Z#evt-1'
        assert item['gsi1pk'] == 'ACTOR#user-1'
        assert item['gsi1sk'] == '2026-09-21T14:13:20.123456Z#evt-1'
        assert item['gsi2pk'] == 'CORR#corr-0001-aaaa'
        assert item['schema_version'] == 2

    def test_ttl_is_epoch_plus_days(self):
        assert build(ttl_days=2)['ttl'] == 1_790_000_000 + 2 * 86400

    def test_identity_fields(self):
        item = build()
        assert item['actor_groups'] == []
        assert (item['actor_username'], item['actor_email']) == ('user-1-name', 'user-1@example.com')
        assert item['source_ip'] == '203.0.113.9'


class TestPromptHandling:
    def test_raw_text_is_never_stored(self):
        item = build(prompt='my secret question', response='my private answer')
        assert 'my secret question' not in json.dumps(item, default=str)
        assert 'my private answer' not in json.dumps(item, default=str)
        assert item['prompt_len'] == len('my secret question')
        assert item['prompt_sha256'] == events.sha256_hex('my secret question')
        assert item['response_sha256'] == events.sha256_hex('my private answer')
        assert 'prompt_prefix' not in item

    def test_prefix_is_redacted_and_limited(self):
        item = build(prompt='mail jane@example.com about 123456789012 and more text', prompt_prefix_chars=20)
        assert item['prompt_prefix'] == 'mail [REDACTED_EMAIL'
        assert 'jane' not in item['prompt_prefix']

    def test_error_text_is_redacted_and_capped(self):
        item = build(error='failed for AKIAIOSFODNN7EXAMPLE ' + 'x' * 1000)  # pragma: allowlist secret  # gitleaks:allow
        assert 'AKIA' not in item['error']
        assert len(item['error']) == events.MAX_ERROR_CHARS


class TestToolsAndModel:
    def test_tool_arguments_are_hashed_not_stored(self):
        item = build(tools=[{'name': 'scan', 'args': {'service': 'ec2'}, 'duration_ms': 12.6, 'status': 'ok'}])
        tool = item['tools'][0]
        assert 'args' not in tool
        assert len(tool['args_sha256']) == 64
        assert (tool['name'], tool['duration_ms'], tool['status']) == ('scan', 12, 'ok')

    def test_model_keys_are_whitelisted(self):
        item = build(model={'model_id': 'm', 'input_tokens': 5, 'prompt_text': 'leak'})
        assert item['model'] == {'model_id': 'm', 'input_tokens': 5}


class TestResource:
    def test_context_account_and_region_fill_the_resource(self):
        ctx = make_ctx(account_id='111122223333', region='eu-west-1')
        item = events.build_event(ctx, 'x', events.SUCCESS, event_id='e', epoch=1.0, ttl_days=1,
                                  resource={'pipeline_id': 'p'})
        assert item['resource'] == {'pipeline_id': 'p', 'account_id': '111122223333', 'region': 'eu-west-1'}

    def test_explicit_resource_wins_over_context(self):
        ctx = make_ctx(account_id='111122223333')
        item = events.build_event(ctx, 'x', events.SUCCESS, event_id='e', epoch=1.0, ttl_days=1,
                                  resource={'account_id': '444455556666'})
        assert item['resource']['account_id'] == '444455556666'


class TestNumbers:
    def test_floats_become_decimals_so_dynamodb_accepts_them(self):
        item = build(details={'desired_value': 0.1, 'nested': [{'ratio': 2.5}]})
        assert item['details']['desired_value'] == Decimal('0.1')
        assert item['details']['nested'][0]['ratio'] == Decimal('2.5')

    def test_non_finite_numbers_are_dropped_to_null(self):
        assert events.to_ddb({'a': float('nan'), 'b': float('inf')}) == {'a': None, 'b': None}
        assert events.to_jsonable({'a': float('nan'), 'b': Decimal('Infinity')}) == {'a': None, 'b': None}

    def test_underflowing_float_becomes_zero(self):
        assert events.to_ddb(1e-200) == Decimal(0)

    def test_decimal_to_json_types(self):
        assert events.to_jsonable({'i': Decimal('3'), 'f': Decimal('3.5')}) == {'i': 3, 'f': 3.5}
        assert isinstance(events.to_jsonable(Decimal('3')), int)

    def test_unknown_objects_are_stringified(self):
        class Thing:
            def __str__(self):
                return 'thing'
        assert events.to_ddb({'t': Thing(), 's': {1, 2}}) == {'t': 'thing', 's': [1, 2]}


class TestFitJson:
    def test_small_payload_is_unchanged(self):
        text, shrunk = events.fit_json({'a': [1, 2]}, 1000)
        assert json.loads(text) == {'a': [1, 2]} and shrunk is False

    def test_oversized_lists_are_halved_and_the_result_is_valid_json(self):
        payload = {'quotas': [{'name': f'quota-{i}', 'pct': i} for i in range(2000)], 'region': 'us-east-1'}
        text, shrunk = events.fit_json(payload, 5000)
        parsed = json.loads(text)
        assert shrunk is True
        assert len(text.encode()) <= 5000
        assert parsed['region'] == 'us-east-1'
        assert parsed['_truncated']['quotas']['total'] == 2000
        assert parsed['_truncated']['quotas']['kept'] == len(parsed['quotas']) < 2000

    def test_long_strings_are_cut_when_lists_are_not_the_problem(self):
        text, shrunk = events.fit_json({'note': 'x' * 10_000}, 2000)
        assert shrunk and len(json.loads(text)['note']) == 500

    def test_stub_is_returned_when_nothing_else_fits(self):
        text, shrunk = events.fit_json({'a': {'b': 'y' * 5000}}, 100)
        assert json.loads(text) == {'_truncated': True, 'original_bytes': len(json.dumps({'a': {'b': 'y' * 5000}}, separators=(',', ':')))}
        assert shrunk

    def test_non_dict_payload_gets_a_stub(self):
        parsed = json.loads(events.fit_json(['z' * 500] * 20, 100)[0])
        assert parsed['_truncated'] is True

    def test_decimals_serialize(self):
        assert json.loads(events.fit_json({'v': Decimal('1.5')}, 100)[0]) == {'v': 1.5}


class TestContext:
    def test_system_context_when_no_request_is_active(self):
        ctx = events.current_context()
        assert ctx.actor.sub == 'system:unknown'
        assert ctx.correlation_id
