# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

import json

import boto3
import pytest
from moto import mock_aws

from session.store import MAX_STORED_BYTES, TOOL_RESULT_MAX_CHARS, SessionStore


@pytest.fixture
def table():
    with mock_aws():
        ddb = boto3.resource('dynamodb', region_name='us-east-1')
        yield ddb.create_table(
            TableName='state', BillingMode='PAY_PER_REQUEST',
            KeySchema=[{'AttributeName': 'pk', 'KeyType': 'HASH'}, {'AttributeName': 'sk', 'KeyType': 'RANGE'}],
            AttributeDefinitions=[{'AttributeName': 'pk', 'AttributeType': 'S'},
                                  {'AttributeName': 'sk', 'AttributeType': 'S'}])


class Clock:
    def __init__(self, now=1_800_000_000.0):
        self.now = now

    def __call__(self):
        return self.now


def user(text):
    return {'role': 'user', 'content': [{'text': text}]}


def assistant(text):
    return {'role': 'assistant', 'content': [{'text': text}]}


def tool_pair(i, result_text='ok'):
    return [
        {'role': 'assistant', 'content': [{'toolUse': {'toolUseId': f't{i}', 'name': 'scan', 'input': {}}}]},
        {'role': 'user', 'content': [{'toolResult': {'toolUseId': f't{i}', 'status': 'success',
                                                      'content': [{'text': result_text}]}}]},
    ]


def turn(i):
    return [user(f'q{i}'), *tool_pair(i), assistant(f'a{i}')]


def store(table, clock=None, **env):
    return SessionStore(table_name=table.name, ddb_resource=boto3.resource('dynamodb', region_name='us-east-1'),
                        clock=clock or Clock())


def test_missing_session_loads_empty(table):
    assert store(table).load('user-a', 'session-1') == []


def test_round_trip(table):
    s = store(table)
    s.save('user-a', 'session-1', [user('hi'), assistant('hello')])

    assert s.load('user-a', 'session-1') == [user('hi'), assistant('hello')]


def test_keys_always_include_the_actor_sub(table):
    s = store(table)
    s.save('user-a', 'session-1', [user('secret'), assistant('reply')])

    assert s.load('user-b', 'session-1') == []
    item = table.get_item(Key={'pk': 'USER#user-a', 'sk': 'SESSION#session-1'})['Item']
    assert item['turn_count'] == 1 and int(item['bytes']) > 0


def test_one_user_cannot_delete_another_users_session(table):
    s = store(table)
    s.save('user-a', 'session-1', [user('x'), assistant('y')])

    assert s.delete('user-b', 'session-1') is False
    assert s.load('user-a', 'session-1') != []


def test_delete_removes_the_session_and_reports_whether_it_existed(table):
    s = store(table)
    s.save('user-a', 'session-1', [user('x'), assistant('y')])

    assert s.delete('user-a', 'session-1') is True
    assert s.load('user-a', 'session-1') == []
    assert s.delete('user-a', 'session-1') is False


def test_expired_items_are_ignored_even_before_dynamodb_removes_them(table):
    clock = Clock()
    s = store(table, clock)
    s.save('user-a', 'session-1', [user('x'), assistant('y')])

    clock.now += 86400 + 1

    assert s.load('user-a', 'session-1') == []


def test_ttl_follows_the_configured_lifetime(table, monkeypatch):
    monkeypatch.setenv('SESSION_TTL_SECONDS', '600')
    clock = Clock()
    s = store(table, clock)
    s.save('user-a', 'session-1', [user('x'), assistant('y')])

    item = table.get_item(Key={'pk': 'USER#user-a', 'sk': 'SESSION#session-1'})['Item']
    assert int(item['ttl']) == int(clock.now) + 600


def test_history_is_cut_at_a_user_message_so_tool_pairs_stay_together(table, monkeypatch):
    monkeypatch.setenv('SESSION_MAX_MESSAGES', '8')
    s = store(table)
    s.save('user-a', 'session-1', [m for i in range(5) for m in turn(i)])

    kept = s.load('user-a', 'session-1')

    assert len(kept) <= 8
    assert kept[0]['role'] == 'user' and 'toolResult' not in kept[0]['content'][0]
    uses = [b['toolUse']['toolUseId'] for m in kept for b in m['content'] if 'toolUse' in b]
    results = [b['toolResult']['toolUseId'] for m in kept for b in m['content'] if 'toolResult' in b]
    assert uses == results and uses


def test_a_single_long_turn_is_kept_whole_rather_than_split(table, monkeypatch):
    monkeypatch.setenv('SESSION_MAX_MESSAGES', '4')
    s = store(table)
    messages = [user('big question'), *tool_pair(1), *tool_pair(2), *tool_pair(3), assistant('done')]
    s.save('user-a', 'session-1', messages)

    assert s.load('user-a', 'session-1') == messages


def test_long_tool_results_are_truncated(table):
    s = store(table)
    s.save('user-a', 'session-1', [user('q'), *tool_pair(1, 'x' * 10_000), assistant('a')])

    text = s.load('user-a', 'session-1')[2]['content'][0]['toolResult']['content'][0]['text']

    assert len(text) == TOOL_RESULT_MAX_CHARS and text.endswith('...[truncated]')


def test_json_tool_results_are_truncated_to_text(table):
    s = store(table)
    big = {'json': {'rows': ['y' * 100] * 100}}
    messages = [user('q'), *tool_pair(1), assistant('a')]
    messages[2]['content'][0]['toolResult']['content'] = [big]
    s.save('user-a', 'session-1', messages)

    part = s.load('user-a', 'session-1')[2]['content'][0]['toolResult']['content'][0]

    assert set(part) == {'text'} and len(part['text']) == TOOL_RESULT_MAX_CHARS


def test_a_dangling_tool_use_from_an_interrupted_run_is_dropped(table):
    s = store(table)
    s.save('user-a', 'session-1', [user('q'), assistant('a'), user('q2'), tool_pair(1)[0]])

    assert s.load('user-a', 'session-1') == [user('q'), assistant('a'), user('q2')]


def test_oldest_turns_are_dropped_to_stay_under_the_size_cap(table, monkeypatch):
    monkeypatch.setenv('SESSION_MAX_MESSAGES', '1000')
    s = store(table)
    filler = 'z' * 60_000
    messages = [m for i in range(8) for m in (user(f'{i}:{filler}'), assistant('ok'))]
    s.save('user-a', 'session-1', messages)

    kept = s.load('user-a', 'session-1')

    assert 0 < len(kept) < len(messages)
    assert len(json.dumps(kept).encode()) <= MAX_STORED_BYTES
    assert kept[-1] == assistant('ok') and kept[0]['role'] == 'user'


def test_a_single_turn_over_the_cap_is_not_stored(table):
    s = store(table)
    s.save('user-a', 'session-1', [user('z' * (MAX_STORED_BYTES + 10)), assistant('ok')])

    assert s.load('user-a', 'session-1') == []


def test_empty_identifiers_are_rejected(table):
    s = store(table)

    with pytest.raises(ValueError):
        s.load('', 'session-1')
    with pytest.raises(ValueError):
        s.save('user-a', '', [])


def test_the_table_name_is_required(monkeypatch):
    monkeypatch.delenv('STATE_TABLE', raising=False)

    with pytest.raises(ValueError, match='STATE_TABLE'):
        SessionStore()


def test_saving_does_not_mutate_the_callers_messages(table):
    s = store(table)
    messages = [user('q'), *tool_pair(1, 'x' * 5000), assistant('a')]

    s.save('user-a', 'session-1', messages)

    assert messages[2]['content'][0]['toolResult']['content'][0]['text'] == 'x' * 5000
