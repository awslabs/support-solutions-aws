# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""WorkloadStore on moto: definitions, limits, optimistic locking, the virtual workload and the scan locks."""

import pytest
from botocore.exceptions import ClientError

import workloads
from workloads import models
from workloads.models import WorkloadError
from workloads.store import (SCAN_LOCK_SECONDS, SCAN_REQUEST_LOCK_SECONDS, WorkloadStore)

from .helpers import Clock

PAYLOAD = {'name': 'Checkout', 'description': '', 'services': ['lambda'], 'accounts': ['self'], 'regions': [],
           'allowed_groups': [], 'watch_threshold_pct': 60, 'scan_enabled': True}


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def store(ddb, clock):
    return WorkloadStore('qs-state', ddb, clock=clock)


def payload(**changes):
    return {**PAYLOAD, **changes}


def test_the_store_needs_a_table():
    with pytest.raises(ValueError):
        WorkloadStore()


def test_a_created_workload_is_stored_with_revision_one_and_its_author(store, state_table):
    workload = store.create('sub-alice', payload(services=['lambda', 'sqs'], accounts=['self', '*']))

    assert models.WORKLOAD_ID_RE.match(workload.workload_id) and workload.workload_id.startswith('checkout-')
    assert workload.revision == 1 and workload.created_by == workload.updated_by == 'sub-alice'
    assert workload.created_at == workload.updated_at == '2025-10-09T08:53:20Z'
    item = state_table.get_item(Key={'pk': 'WORKLOAD', 'sk': f'W#{workload.workload_id}'})['Item']
    assert 'ttl' not in item and item['services'] == ['lambda', 'sqs'] and item['revision'] == 1
    assert store.get(workload.workload_id) == workload


def test_the_fifty_first_workload_is_refused_and_the_virtual_override_does_not_count(store):
    store.update('sub-alice', 'all', {'scan_enabled': False}, 0)          # an override item exists in the partition
    for i in range(50):
        store.create('sub-alice', payload(name=f'Workload {i}'))
    with pytest.raises(WorkloadError) as caught:
        store.create('sub-alice', payload(name='One too many'))
    assert caught.value.status == 409 and caught.value.code == 'workload_limit_reached' and caught.value.extra == {'limit': 50}
    assert len(store.list()) == 51                                          # the virtual workload plus fifty


def test_exactly_fifty_fit_with_an_override_present(store):
    store.update('sub-alice', 'all', {'watch_threshold_pct': 55}, 0)
    for i in range(50):
        store.create('sub-alice', payload(name=f'W{i}'))
    assert len([w for w in store.list() if not w.virtual]) == 50


def test_a_name_clash_ignores_case(store):
    store.create('sub-alice', payload(name='Checkout'))
    with pytest.raises(WorkloadError) as caught:
        store.create('sub-alice', payload(name='CHECKOUT'))
    assert caught.value.status == 409 and caught.value.code == 'workload_name_taken'


def test_a_stale_revision_is_a_conflict_that_names_the_current_one(store):
    workload = store.create('sub-alice', payload())
    updated = store.update('sub-bob', workload.workload_id, payload(services=['sqs']), 1)
    assert updated.revision == 2 and updated.updated_by == 'sub-bob' and updated.created_by == 'sub-alice'
    with pytest.raises(WorkloadError) as caught:
        store.update('sub-carol', workload.workload_id, payload(services=['ec2']), 1)
    assert caught.value.status == 409 and caught.value.code == 'revision_conflict'
    assert caught.value.extra == {'current_revision': 2}
    assert store.get(workload.workload_id).services == ('sqs',)


def test_a_rename_may_not_take_another_workloads_name_but_may_keep_its_own(store):
    first = store.create('sub-alice', payload(name='First'))
    second = store.create('sub-alice', payload(name='Second'))
    with pytest.raises(WorkloadError) as caught:
        store.update('sub-alice', second.workload_id, payload(name='first'), 1)
    assert caught.value.code == 'workload_name_taken'
    assert store.update('sub-alice', first.workload_id, payload(name='FIRST'), 1).name == 'FIRST'


def test_updating_an_unknown_workload_is_not_found(store):
    with pytest.raises(WorkloadError) as caught:
        store.update('sub-alice', 'nothing-ab12', payload(), 1)
    assert caught.value.status == 404 and caught.value.code == 'workload_not_found'


def test_a_workload_deleted_between_the_read_and_the_write_is_not_found(store, monkeypatch):
    workload = store.create('sub-alice', payload())
    real_get = store.get
    calls = []

    def racing_get(workload_id):
        calls.append(workload_id)
        found = real_get(workload_id)
        if len(calls) == 1:
            store.delete(workload_id)
        return found

    monkeypatch.setattr(store, 'get', racing_get)
    with pytest.raises(WorkloadError) as caught:
        store.update('sub-alice', workload.workload_id, payload(services=['sqs']), 1)
    assert caught.value.code == 'workload_not_found'


def test_delete_returns_the_definition_and_leaves_history(store, state_table):
    workload = store.create('sub-alice', payload())
    state_table.put_item(Item={'pk': f'WLSNAP#{workload.workload_id}', 'sk': 'H#20251009T0853Z', 'ttl': 2_000_000_000})

    removed = store.delete(workload.workload_id)

    assert removed == workload and store.get(workload.workload_id) is None
    assert state_table.get_item(Key={'pk': f'WLSNAP#{workload.workload_id}', 'sk': 'H#20251009T0853Z'}).get('Item')
    with pytest.raises(WorkloadError) as caught:
        store.delete(workload.workload_id)
    assert caught.value.status == 404


def test_the_virtual_workload_cannot_be_deleted(store):
    with pytest.raises(WorkloadError) as caught:
        store.delete('all')
    assert caught.value.status == 400 and caught.value.code == 'workload_protected'


def test_the_virtual_workload_always_exists_and_takes_an_override(store, state_table, clock):
    base = store.get('all')
    assert base.virtual and (base.scan_enabled, base.watch_threshold_pct, base.revision) == (True, 60, 0)
    assert [w.workload_id for w in store.list()] == ['all']

    first = store.update('sub-alice', 'all', {'scan_enabled': False}, 0)
    assert (first.scan_enabled, first.watch_threshold_pct, first.revision) == (False, 60, 1)
    second = store.update('sub-alice', 'all', {'watch_threshold_pct': 70}, 1)
    assert (second.scan_enabled, second.watch_threshold_pct, second.revision) == (False, 70, 2)
    item = state_table.get_item(Key={'pk': 'WORKLOAD', 'sk': 'W#all'})['Item']
    assert item['workload_id'] == 'all' and item['revision'] == 2 and 'services' not in item

    with pytest.raises(WorkloadError) as caught:
        store.update('sub-alice', 'all', {'scan_enabled': True}, 1)
    assert caught.value.code == 'revision_conflict' and caught.value.extra == {'current_revision': 2}
    assert store.get('all').revision == 2 and store.list()[0].watch_threshold_pct == 70


def test_the_first_override_write_cannot_be_overwritten_by_a_second_writer_with_revision_zero(store, monkeypatch):
    store.update('sub-alice', 'all', {'scan_enabled': False}, 0)
    stale = store.get('all')
    monkeypatch.setattr(store, 'get', lambda workload_id: models.virtual_all() if workload_id == 'all' else None)
    with pytest.raises(WorkloadError) as caught:
        store.update('sub-bob', 'all', {'scan_enabled': True}, 0)
    assert caught.value.code == 'revision_conflict'
    monkeypatch.undo()
    assert stale.revision == 1


def test_the_list_puts_the_virtual_workload_first_then_names_in_any_case_order(store):
    for name in ('beta', 'Alpha', 'gamma'):
        store.create('sub-alice', payload(name=name))
    assert [w.name for w in store.list()] == ['All accounts', 'Alpha', 'beta', 'gamma']


def test_scan_state_is_one_put_with_a_seven_day_ttl(store, state_table, clock):
    assert store.scan_state() is None
    store.put_scan_state({'next_cursor': '444455556666', 'scan_id': 'abc', 'scanned_at': 1, 'truncated': True,
                          'targets_planned': 9, 'ttl': 5})
    state = store.scan_state()
    assert state['next_cursor'] == '444455556666' and state['targets_planned'] == 9 and state['truncated'] is True
    assert state['ttl'] == int(clock.now) + 7 * 86400 and state['schema_version'] == 1
    store.put_scan_state({'next_cursor': ''})
    assert store.scan_state()['next_cursor'] == '' and 'targets_planned' not in store.scan_state()


def test_a_second_request_lock_within_two_minutes_is_refused_and_an_expired_one_is_taken_over(store, clock):
    assert SCAN_REQUEST_LOCK_SECONDS == 120 and SCAN_LOCK_SECONDS == 900
    assert store.acquire_request_lock('checkout-ab12') is True
    clock.advance(119)
    assert store.acquire_request_lock('checkout-ab12') is False
    assert store.acquire_request_lock('other-ab12') is True and store.acquire_request_lock('full') is True
    clock.advance(2)
    assert store.acquire_request_lock('checkout-ab12') is True      # its 120 seconds are over
    assert store.acquire_request_lock('full') is False              # taken at 119 seconds, still held


def test_the_request_lock_compares_the_clock_not_dynamodb_ttl_deletion(store, state_table, clock):
    store.acquire_request_lock('full')
    item = state_table.get_item(Key={'pk': 'WLSCAN', 'sk': 'REQUEST#full'})['Item']
    assert item['ttl'] == int(clock.now) + 120            # still in the table after it expired: the condition decides
    clock.advance(500)
    assert state_table.get_item(Key={'pk': 'WLSCAN', 'sk': 'REQUEST#full'}).get('Item')
    assert store.acquire_request_lock('full') is True


def test_the_run_lock_is_single_holder_and_released_only_by_its_owner(store, state_table, clock):
    assert store.acquire_scan_lock('scan-1') is True
    assert store.acquire_scan_lock('scan-2') is False
    store.release_scan_lock('scan-2')                       # not the owner: nothing happens
    assert store.acquire_scan_lock('scan-3') is False
    store.release_scan_lock('scan-1')
    assert state_table.get_item(Key={'pk': 'WLSCAN', 'sk': 'LOCK'}).get('Item') is None
    assert store.acquire_scan_lock('scan-2') is True
    store.release_scan_lock('scan-1')
    assert store.acquire_scan_lock('scan-4') is False       # scan-2 still holds it


def test_a_killed_runs_lock_expires_after_fifteen_minutes(store, clock):
    assert store.acquire_scan_lock('scan-1') is True
    clock.advance(SCAN_LOCK_SECONDS - 1)
    assert store.acquire_scan_lock('scan-2') is False
    clock.advance(2)
    assert store.acquire_scan_lock('scan-2') is True


def test_releasing_a_lock_that_is_gone_is_silent(store):
    store.release_scan_lock('nobody')


def test_the_store_issues_only_query_getitem_putitem_and_deleteitem(ddb, clock):
    operations = []
    ddb.meta.client.meta.events.register('before-call.dynamodb.*', lambda model, **kw: operations.append(model.name))
    store = WorkloadStore('qs-state', ddb, clock=clock)

    workload = store.create('sub-alice', payload())
    store.update('sub-alice', workload.workload_id, payload(services=['sqs']), 1)
    store.update('sub-alice', 'all', {'scan_enabled': False}, 0)
    store.list(), store.get(workload.workload_id), store.scan_state()
    store.put_scan_state({'next_cursor': ''})
    store.acquire_request_lock('full'), store.acquire_scan_lock('s'), store.release_scan_lock('s')
    store.delete(workload.workload_id)

    assert set(operations) <= {'Query', 'GetItem', 'PutItem', 'DeleteItem'}, set(operations)
    assert {'Query', 'GetItem', 'PutItem', 'DeleteItem'} == set(operations)


class OneItemPages:
    """The table as DynamoDB serves a result larger than a page: one item per page, and behind a filter even empty pages that
    still say there is more to read."""

    def __init__(self, table):
        self._table = table
        self.queries = 0

    def query(self, **kwargs):
        self.queries += 1
        return self._table.query(**{**kwargs, 'Limit': 1})

    def __getattr__(self, name):
        return getattr(self._table, name)


def test_every_workload_is_listed_and_named_when_the_table_answers_one_item_at_a_time(store):
    created = [store.create('sub-alice', payload(name=f'Workload {n}')) for n in range(5)]
    store.update('sub-alice', 'all', {'scan_enabled': False}, 0)          # the override item sits in the same partition
    pages = OneItemPages(store._table)
    store._table = pages

    listed = store.list()
    names = store._names()

    assert [w.workload_id for w in listed if not w.virtual] == [w.workload_id for w in created]
    assert listed[0].virtual and listed[0].scan_enabled is False           # the override was read from a later page too
    assert names == {w.workload_id: w.name for w in created}
    assert pages.queries >= 12


class BrokenDelete:
    """A table whose delete_item fails with the given exception."""

    def __init__(self, table, failure):
        self._table = table
        self._failure = failure

    def delete_item(self, **kwargs):
        raise self._failure

    def __getattr__(self, name):
        return getattr(self._table, name)


def throttled():
    return ClientError({'Error': {'Code': 'ThrottlingException', 'Message': 'secret internal detail'}}, 'DeleteItem')


@pytest.mark.parametrize('release, acquire, failure, logged', [
    ('release_request_lock', 'acquire_request_lock', throttled(), 'ClientError'),
    ('release_request_lock', 'acquire_request_lock', RuntimeError('secret internal detail'), 'RuntimeError'),
    ('release_scan_lock', 'acquire_scan_lock', throttled(), 'ThrottlingException'),
    ('release_scan_lock', 'acquire_scan_lock', RuntimeError('secret internal detail'), 'RuntimeError'),
])
def test_a_lock_that_cannot_be_given_back_is_logged_by_the_kind_of_failure_and_never_raised(store, caplog, release, acquire,
                                                                                            failure, logged):
    assert getattr(store, acquire)('web-1b98') is True
    store._table = BrokenDelete(store._table, failure)

    with caplog.at_level('WARNING', logger='workloads.store'):
        getattr(store, release)('web-1b98')

    assert logged in caplog.text and 'secret' not in caplog.text
    store._table = store._table._table
    assert getattr(store, acquire)('web-1b98') is False                    # still held: it expires by itself


def test_the_package_accessors_build_one_store_per_process_and_clear_caches_drops_them(state_table):
    first = workloads.workload_store()
    assert workloads.workload_store() is first and isinstance(first, WorkloadStore)
    assert workloads.snapshot_store() is workloads.snapshot_store()
    workloads.clear_caches()
    assert workloads.workload_store() is not first
