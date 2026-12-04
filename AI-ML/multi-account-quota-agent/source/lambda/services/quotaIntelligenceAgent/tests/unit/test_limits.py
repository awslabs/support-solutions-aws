# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

from datetime import datetime, timezone

import boto3
import pytest
from moto import mock_aws

from limits import LimitExceeded, UsageLimiter


class Clock:
    def __init__(self, now):
        self.now = now

    def __call__(self):
        return self.now


NOON = datetime(2026, 10, 9, 12, 0, tzinfo=timezone.utc).timestamp()


@pytest.fixture
def table():
    with mock_aws():
        ddb = boto3.resource('dynamodb', region_name='us-east-1')
        yield ddb.create_table(
            TableName='state', BillingMode='PAY_PER_REQUEST',
            KeySchema=[{'AttributeName': 'pk', 'KeyType': 'HASH'}, {'AttributeName': 'sk', 'KeyType': 'RANGE'}],
            AttributeDefinitions=[{'AttributeName': 'pk', 'AttributeType': 'S'},
                                  {'AttributeName': 'sk', 'AttributeType': 'S'}])


def limiter(table, clock=None):
    return UsageLimiter(table.name, boto3.resource('dynamodb', region_name='us-east-1'), clock or Clock(NOON))


def item(table, sub='user-a', day='20261009'):
    return table.get_item(Key={'pk': f'USAGE#{sub}', 'sk': f'DAY#{day}'}).get('Item')


def test_requests_are_counted_per_user_and_day(table):
    lim = limiter(table)
    lim.start_request('user-a')
    lim.start_request('user-a')
    lim.start_request('user-b')

    assert int(item(table)['requests']) == 2
    assert int(item(table, 'user-b')['requests']) == 1


def test_the_request_cap_is_enforced_and_reports_usage_and_reset_time(table, monkeypatch):
    monkeypatch.setenv('USER_DAILY_MAX_REQUESTS', '2')
    lim = limiter(table)
    lim.start_request('user-a')
    lim.start_request('user-a')

    with pytest.raises(LimitExceeded) as caught:
        lim.start_request('user-a')

    exc = caught.value
    assert (exc.limit, exc.used, exc.kind) == (2, 2, 'requests')
    assert exc.resets_at == '2026-10-10T00:00:00+00:00'
    assert int(item(table)['requests']) == 2


def test_the_token_cap_blocks_the_next_request(table, monkeypatch):
    monkeypatch.setenv('USER_DAILY_MAX_TOKENS', '1000')
    lim = limiter(table)
    lim.start_request('user-a')
    lim.record_tokens('user-a', 900, 150)

    with pytest.raises(LimitExceeded) as caught:
        lim.start_request('user-a')

    assert (caught.value.kind, caught.value.limit, caught.value.used) == ('tokens', 1000, 1050)


def test_tokens_accumulate(table):
    lim = limiter(table)
    lim.record_tokens('user-a', 100, 20)
    lim.record_tokens('user-a', 50, 10)

    stored = item(table)
    assert (int(stored['input_tokens']), int(stored['output_tokens']), int(stored['total_tokens'])) == (150, 30, 180)


def test_the_cap_resets_on_a_new_day(table, monkeypatch):
    monkeypatch.setenv('USER_DAILY_MAX_REQUESTS', '1')
    clock = Clock(NOON)
    lim = limiter(table, clock)
    lim.start_request('user-a')

    clock.now += 86400
    lim.start_request('user-a')

    assert int(item(table, day='20261010')['requests']) == 1


def test_items_expire_after_three_days(table):
    limiter(table).start_request('user-a')

    assert int(item(table)['ttl']) == int(NOON) + 3 * 86400


def test_approvers_are_not_exempt(table, monkeypatch):
    monkeypatch.setenv('USER_DAILY_MAX_REQUESTS', '1')
    lim = limiter(table)
    lim.start_request('approver-sub')

    with pytest.raises(LimitExceeded):
        lim.start_request('approver-sub')


def test_a_blank_actor_is_rejected(table):
    with pytest.raises(ValueError):
        limiter(table).start_request('')


def test_other_dynamodb_errors_are_not_mistaken_for_a_limit(monkeypatch):
    with mock_aws():
        boto3.resource('dynamodb', region_name='us-east-1')
        lim = UsageLimiter('missing-table', clock=Clock(NOON))

        with pytest.raises(Exception) as caught:
            lim.start_request('user-a')

    assert not isinstance(caught.value, LimitExceeded)


def test_invalid_cap_settings_fall_back_to_defaults(table, monkeypatch):
    monkeypatch.setenv('USER_DAILY_MAX_REQUESTS', 'many')
    monkeypatch.setenv('USER_DAILY_MAX_TOKENS', '-5')

    lim = limiter(table)

    assert (lim._max_requests, lim._max_tokens) == (300, 1500000)
