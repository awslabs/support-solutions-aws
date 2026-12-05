# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

import boto3
import pytest
from moto import mock_aws

from dedupe import ADMITTED, SKIPPED_COOLDOWN, SKIPPED_DAILY_CAP, ProactiveDeduper


class Clock:
    def __init__(self, now=1_800_000_000.0):
        self.now = now

    def __call__(self):
        return self.now


@pytest.fixture
def table():
    with mock_aws():
        ddb = boto3.resource('dynamodb', region_name='us-east-1')
        yield ddb.create_table(
            TableName='state', BillingMode='PAY_PER_REQUEST',
            KeySchema=[{'AttributeName': 'pk', 'KeyType': 'HASH'}, {'AttributeName': 'sk', 'KeyType': 'RANGE'}],
            AttributeDefinitions=[{'AttributeName': 'pk', 'AttributeType': 'S'},
                                  {'AttributeName': 'sk', 'AttributeType': 'S'}])


def deduper(table, clock):
    return ProactiveDeduper(table.name, boto3.resource('dynamodb', region_name='us-east-1'), clock)


ARGS = ('111111111111', 'us-east-1', 'ec2', 'L-1216C47A')


def test_the_first_event_is_admitted_and_a_repeat_is_skipped(table):
    d = deduper(table, Clock())

    assert d.admit(*ARGS, 'WARN').reason == ADMITTED
    skipped = d.admit(*ARGS, 'WARN')

    assert (skipped.allowed, skipped.reason) == (False, SKIPPED_COOLDOWN)


def test_a_different_quota_account_or_region_is_independent(table):
    d = deduper(table, Clock())
    d.admit(*ARGS, 'WARN')

    assert d.admit('222222222222', *ARGS[1:], 'WARN').allowed
    assert d.admit(ARGS[0], 'eu-west-1', *ARGS[2:], 'WARN').allowed
    assert d.admit(*ARGS[:3], 'L-OTHER000', 'WARN').allowed


def test_escalation_from_warn_to_error_is_analyzed_again(table):
    d = deduper(table, Clock())
    d.admit(*ARGS, 'WARN')

    assert d.admit(*ARGS, 'ERROR').allowed
    assert not d.admit(*ARGS, 'ERROR').allowed


def test_a_warn_after_an_error_is_still_in_cooldown(table):
    d = deduper(table, Clock())
    d.admit(*ARGS, 'ERROR')

    assert not d.admit(*ARGS, 'WARN').allowed


def test_the_quota_is_analyzed_again_after_the_cooldown(table, monkeypatch):
    monkeypatch.setenv('PROACTIVE_COOLDOWN_SECONDS', '3600')
    clock = Clock()
    d = deduper(table, clock)
    d.admit(*ARGS, 'WARN')

    clock.now += 3601

    assert d.admit(*ARGS, 'WARN').allowed


def test_the_daily_cap_limits_analyses_across_quotas(table, monkeypatch):
    monkeypatch.setenv('PROACTIVE_DAILY_MAX', '2')
    d = deduper(table, Clock())

    assert d.admit(*ARGS[:3], 'L-AAAAAAAA', 'WARN').allowed
    assert d.admit(*ARGS[:3], 'L-BBBBBBBB', 'WARN').allowed
    capped = d.admit(*ARGS[:3], 'L-CCCCCCCC', 'WARN')

    assert (capped.allowed, capped.reason) == (False, SKIPPED_DAILY_CAP)


def test_a_quota_skipped_by_the_cap_keeps_no_cooldown(table, monkeypatch):
    monkeypatch.setenv('PROACTIVE_DAILY_MAX', '1')
    clock = Clock()
    d = deduper(table, clock)
    d.admit(*ARGS[:3], 'L-AAAAAAAA', 'WARN')
    assert not d.admit(*ARGS, 'WARN').allowed

    clock.now += 86400

    assert d.admit(*ARGS, 'WARN').allowed


def test_a_cooldown_skip_does_not_use_up_the_daily_budget(table, monkeypatch):
    monkeypatch.setenv('PROACTIVE_DAILY_MAX', '2')
    d = deduper(table, Clock())
    d.admit(*ARGS, 'WARN')
    d.admit(*ARGS, 'WARN')

    assert d.admit(*ARGS[:3], 'L-OTHER000', 'WARN').allowed


def test_unknown_severity_is_rejected(table):
    with pytest.raises(ValueError, match='severity'):
        deduper(table, Clock()).admit(*ARGS, 'OK')


def test_severity_is_case_insensitive(table):
    d = deduper(table, Clock())

    assert d.admit(*ARGS, 'warn').allowed
    assert not d.admit(*ARGS, 'WARN').allowed


def test_event_and_scan_scopes_keep_separate_daily_counters(table, monkeypatch):
    monkeypatch.setenv('PROACTIVE_DAILY_MAX', '1')
    clock = Clock()
    events = deduper(table, clock)
    scan = ProactiveDeduper(table.name, boto3.resource('dynamodb', region_name='us-east-1'), clock, scope='FLEET')

    assert events.admit('111111111111', 'us-east-1', 'ec2', 'L-1', 'WARN').allowed
    assert events.admit('111111111111', 'us-east-1', 'ec2', 'L-2', 'WARN').reason == SKIPPED_DAILY_CAP
    # the event counter is exhausted, the scan still has its own slot
    assert scan.admit('111111111111', 'us-east-1', 'ec2', 'L-3', 'WARN').allowed
    assert scan.admit('111111111111', 'us-east-1', 'ec2', 'L-4', 'WARN').reason == SKIPPED_DAILY_CAP


def test_the_daily_cap_defaults_to_fifty(table, monkeypatch):
    monkeypatch.delenv('PROACTIVE_DAILY_MAX', raising=False)
    assert deduper(table, Clock())._daily_max == 50


def test_a_released_admission_is_reported_again_and_gives_back_its_daily_slot(table, monkeypatch):
    monkeypatch.setenv('PROACTIVE_DAILY_MAX', '1')
    d = deduper(table, Clock())
    assert d.admit(*ARGS, 'WARN').allowed
    assert not d.admit(*ARGS[:3], 'L-OTHER000', 'WARN').allowed        # the one daily slot is taken

    d.release(*ARGS)

    assert d.admit(*ARGS, 'WARN').allowed                              # cooldown and slot are both free again


def test_releasing_something_never_admitted_is_harmless(table):
    d = deduper(table, Clock())
    d.release(*ARGS)
    d.release(*ARGS)
    assert d.admit(*ARGS, 'WARN').allowed


# ---------------------------------------------------------------- the time-to-live of the rows

def day_of(clock):
    from datetime import datetime, timezone
    return datetime.fromtimestamp(int(clock.now), tz=timezone.utc).strftime('%Y%m%d')


def test_the_daily_counter_outlives_the_day_so_that_dynamodb_ttl_cannot_reset_the_cap(table):
    """A counter row that DynamoDB deleted during the day would start the cap again from zero."""
    clock = Clock()
    deduper(table, clock).admit(*ARGS, 'WARN')

    item = table.get_item(Key={'pk': f'ANALYSIS#DAY#{day_of(clock)}', 'sk': 'BUDGET'})['Item']

    assert int(item['ttl']) >= int(clock.now) + 2 * 86400
    assert int(item['ttl']) == int(clock.now) + 3 * 86400


def test_the_counter_of_the_scan_outlives_the_day_too(table):
    clock = Clock()
    ProactiveDeduper(table.name, boto3.resource('dynamodb', region_name='us-east-1'), clock, scope='FLEET').admit(*ARGS, 'WARN')

    item = table.get_item(Key={'pk': f'ANALYSIS#DAY#{day_of(clock)}', 'sk': 'BUDGET#FLEET'})['Item']

    assert int(item['ttl']) == int(clock.now) + 3 * 86400


def test_the_cooldown_row_expires_after_the_cooldown(table, monkeypatch):
    monkeypatch.setenv('PROACTIVE_COOLDOWN_SECONDS', '7200')
    clock = Clock()
    deduper(table, clock).admit(*ARGS, 'WARN')

    item = table.get_item(Key={'pk': 'ANALYSIS#' + '#'.join(ARGS), 'sk': 'COOLDOWN'})['Item']

    assert int(item['ttl']) == int(clock.now) + 7200 and int(item['severity_rank']) == 1


# ---------------------------------------------------------------- a read-only look at the cooldown

def write_count(table):
    return table.scan()['Count']


def test_a_quota_with_no_row_is_not_held_and_the_look_writes_nothing(table):
    d = deduper(table, Clock())

    assert d.is_held(*ARGS, 'WARN') is False
    assert write_count(table) == 0


def test_a_quota_inside_its_cooldown_is_held_for_the_same_or_a_lower_severity_only(table):
    d = deduper(table, Clock())
    d.admit(*ARGS, 'WARN')

    assert d.is_held(*ARGS, 'WARN') is True
    assert d.is_held(*ARGS, 'ERROR') is False                      # an escalation would be admitted again
    d.admit(*ARGS, 'ERROR')
    assert d.is_held(*ARGS, 'ERROR') is True and d.is_held(*ARGS, 'WARN') is True


def test_is_held_agrees_with_admit_at_the_edges_of_the_cooldown(table, monkeypatch):
    monkeypatch.setenv('PROACTIVE_COOLDOWN_SECONDS', '3600')
    clock = Clock()
    d = deduper(table, clock)
    d.admit(*ARGS, 'WARN')
    for offset in (0, 1, 3599, 3600, 3601, 90_000):
        clock.now = 1_800_000_000.0 + offset
        held = d.is_held(*ARGS, 'WARN')
        probe = ProactiveDeduper(table.name, boto3.resource('dynamodb', region_name='us-east-1'), clock)
        # admit() is the authority: the look must predict it (a successful probe takes the slot, so ask last)
        assert held is (not probe.admit(*ARGS, 'WARN').allowed), offset
        if not held:
            break


def test_a_row_that_dynamodb_has_not_deleted_yet_is_not_held_after_its_cooldown(table, monkeypatch):
    monkeypatch.setenv('PROACTIVE_COOLDOWN_SECONDS', '3600')
    clock = Clock()
    d = deduper(table, clock)
    d.admit(*ARGS, 'WARN')
    clock.now += 3601                                              # the row is still in the table (its deletion lags)

    assert table.get_item(Key={'pk': 'ANALYSIS#' + '#'.join(ARGS), 'sk': 'COOLDOWN'}).get('Item')
    assert d.is_held(*ARGS, 'WARN') is False


def test_the_cooldown_states_of_many_findings_come_from_batched_reads(table, monkeypatch):
    monkeypatch.setenv('PROACTIVE_DAILY_MAX', '1000')
    d = deduper(table, Clock())
    findings = [('111111111111', 'us-east-1', 'ec2', f'L-{n:04d}', 'WARN') for n in range(250)]
    for finding in findings[:120]:
        d.admit(*finding)

    states = d.cooldown_states(findings)

    assert len(states) == 250
    assert sum(1 for s in states.values() if s.held) == 120
    assert all(s.last_admitted == 1_800_000_000 for key, s in states.items() if s.held)
    assert all(s.last_admitted == 0 for s in states.values() if not s.held)
    assert write_count(table) > 0 and d.cooldown_states([]) == {}


def test_the_look_reports_when_a_finding_was_last_admitted_even_after_the_cooldown(table, monkeypatch):
    monkeypatch.setenv('PROACTIVE_COOLDOWN_SECONDS', '3600')
    clock = Clock()
    d = deduper(table, clock)
    d.admit(*ARGS, 'WARN')
    clock.now += 7200

    [state] = d.cooldown_states([(*ARGS, 'WARN')]).values()

    assert state.held is False and state.last_admitted == 1_800_000_000


def test_duplicate_findings_are_looked_up_once(table):
    d = deduper(table, Clock())
    d.admit(*ARGS, 'WARN')

    states = d.cooldown_states([(*ARGS, 'WARN'), (*ARGS, 'ERROR'), (*ARGS, 'WARN')])

    assert len(states) == 1


def test_the_slots_left_today_are_read_without_taking_one(table, monkeypatch):
    monkeypatch.setenv('PROACTIVE_DAILY_MAX', '3')
    clock = Clock()
    d = deduper(table, clock)
    assert d.daily_slots_left() == 3 and write_count(table) == 0
    d.admit(*ARGS[:3], 'L-AAAAAAAA', 'WARN')
    d.admit(*ARGS[:3], 'L-BBBBBBBB', 'WARN')
    assert d.daily_slots_left() == 1
    d.admit(*ARGS[:3], 'L-CCCCCCCC', 'WARN')
    assert d.daily_slots_left() == 0
    clock.now += 86400
    assert d.daily_slots_left() == 3                            # a new UTC day, a new counter


def test_the_slots_of_the_scan_and_of_the_events_are_counted_apart(table, monkeypatch):
    monkeypatch.setenv('PROACTIVE_DAILY_MAX', '2')
    clock = Clock()
    scan = ProactiveDeduper(table.name, boto3.resource('dynamodb', region_name='us-east-1'), clock, scope='FLEET')
    events = deduper(table, clock)
    scan.admit(*ARGS, 'WARN')
    assert scan.daily_slots_left() == 1 and events.daily_slots_left() == 2
