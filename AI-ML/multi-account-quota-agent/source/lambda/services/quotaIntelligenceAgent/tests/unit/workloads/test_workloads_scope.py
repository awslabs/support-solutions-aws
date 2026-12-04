# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Selector entries of a workload resolved against the account registry."""

from collections import Counter

import pytest

from accounts.models import STATUS_DISABLED, STATUS_ERROR, STATUS_PENDING_ROLE
from workloads import scope, models
from workloads.models import WorkloadError, WorkloadScope
from workloads.store import WorkloadStore

from .helpers import ACCOUNT_A, ACCOUNT_B, ORG, OU_DEV, OU_PROD, account, approver_ctx, ctx_for
from .selection_fake import FakeRegistry

MEMBER_1, MEMBER_2, MEMBER_3 = '600000000001', '600000000002', '600000000003'


@pytest.fixture
def registry():
    return FakeRegistry([
        account(ACCOUNT_A, 'Team A prod', groups=('team-a',)),
        account(ACCOUNT_B, 'Team B prod', groups=('team-b',)),
        account(MEMBER_1, 'Member one', org=ORG, ou_path=('ou-ab12-00000000', OU_PROD)),
        account(MEMBER_2, 'Member two', org=ORG, ou_path=('ou-ab12-00000000', OU_DEV)),
        account(MEMBER_3, 'Member three', org=ORG, ou_path=(OU_PROD,), status=STATUS_PENDING_ROLE),
        account('700000000001', 'Disabled one', status=STATUS_DISABLED),
        account('700000000002', 'Broken one', status=STATUS_ERROR),
    ])


def resolve(registry, entries, ctx=None, **kwargs):
    return scope.resolve_entries(registry, ctx or approver_ctx(), entries, **kwargs)


def test_star_is_the_hub_and_every_live_account_but_not_pending_or_disabled_ones(registry):
    resolved = resolve(registry, ['*'])
    assert set(resolved.ids) == {'self', ACCOUNT_A, ACCOUNT_B, MEMBER_1, MEMBER_2, '700000000002'}
    assert resolved.unmatched == () and resolved.ids[0] == 'self'


def test_self_and_a_bare_id_resolve_to_themselves(registry):
    assert resolve(registry, ['self']).ids == ('self',)
    assert resolve(registry, [ACCOUNT_A]).ids == (ACCOUNT_A,)
    assert resolve(registry, ['self', ACCOUNT_A, ACCOUNT_A]).ids == ('self', ACCOUNT_A)


def test_an_organization_or_an_ou_resolves_to_its_live_members(registry):
    assert set(resolve(registry, [ORG]).ids) == {MEMBER_1, MEMBER_2}
    assert set(resolve(registry, [f'{ORG}/{OU_PROD}']).ids) == {MEMBER_1}
    assert set(resolve(registry, [f'{ORG}/ou-ab12-00000000']).ids) == {MEMBER_1, MEMBER_2}      # descendants included
    assert set(resolve(registry, [f'{ORG}/{OU_DEV}', ACCOUNT_B]).ids) == {MEMBER_2, ACCOUNT_B}


def test_pending_role_members_are_left_out_unless_asked_for(registry):
    assert MEMBER_3 not in resolve(registry, [ORG]).ids and MEMBER_3 not in resolve(registry, ['*']).ids
    assert MEMBER_3 in resolve(registry, [ORG], include_pending=True).ids
    assert MEMBER_3 in resolve(registry, [f'{ORG}/{OU_PROD}'], include_pending=True).ids
    assert MEMBER_3 in resolve(registry, ['*'], include_pending=True).ids
    assert MEMBER_3 in resolve(registry, [MEMBER_3]).ids                   # an explicit id passes through


def test_a_selector_with_no_match_is_reported_not_raised(registry):
    resolved = resolve(registry, ['o-zzzzzzzzzz', ACCOUNT_A, f'{ORG}/ou-zz99-99999999', '123412341234'])
    assert resolved.ids == (ACCOUNT_A,) and resolved.unmatched == ('o-zzzzzzzzzz', f'{ORG}/ou-zz99-99999999', '123412341234')
    assert resolve(registry, []).ids == () and resolve(registry, ['o-zzzzzzzzzz']).ids == ()


def test_a_stored_entry_that_is_no_longer_valid_counts_as_unmatched(registry):
    assert resolve(registry, ['r-garbage', ACCOUNT_A]).unmatched == ('r-garbage',)


def test_inaccessible_accounts_are_never_matched_for_a_caller_without_access(registry):
    stranger = ctx_for('sub-eve', ())
    assert resolve(registry, [ACCOUNT_A, ACCOUNT_B, ORG], stranger).ids == ()
    assert resolve(registry, [ACCOUNT_A, ACCOUNT_B, ORG], stranger).unmatched == (ACCOUNT_A, ACCOUNT_B, ORG)
    member = ctx_for('sub-bob', ('team-a',))
    assert set(resolve(registry, ['*'], member).ids) == {'self', ACCOUNT_A}
    assert resolve(registry, [ACCOUNT_A, ACCOUNT_B], member).ids == (ACCOUNT_A,)


def test_one_listing_serves_all_selectors_of_one_resolution(registry):
    resolve(registry, ['*', ORG, f'{ORG}/{OU_PROD}', ACCOUNT_A, 'self'])
    assert registry.list_calls == 1


def test_a_shared_index_costs_no_further_listing(registry):
    from accounts import selection
    index = selection.build_index(registry, approver_ctx())
    for _ in range(5):
        resolve(registry, ['*', ORG], index=index)
    assert registry.list_calls == 1


def test_org_selector_picks_up_members_added_after_save(registry):
    entries = [ORG]
    before = resolve(registry, entries).ids
    registry.views.append(account('600000000099', 'New member', org=ORG, ou_path=(OU_PROD,)))
    after = resolve(registry, entries).ids
    assert set(after) - set(before) == {'600000000099'}
    assert set(resolve(registry, [f'{ORG}/{OU_PROD}']).ids) >= {'600000000099'}


def test_validate_entries_normalises_and_reports_the_position():
    assert scope.validate_entries(['', 'self', '*', '*', ACCOUNT_A]) == ['self', '*', ACCOUNT_A]
    with pytest.raises(ValueError, match=r'accounts\[1\] must be an account ID'):
        scope.validate_entries(['self', 'nonsense'])
    with pytest.raises(ValueError, match='at most 200'):
        scope.validate_entries([f'{i:012d}' for i in range(201)])


# ------------------------------------------------------------------------------------------- for_request

@pytest.fixture
def store(ddb):
    return WorkloadStore('qs-state', ddb)


def payload(**changes):
    return {'name': 'Checkout', 'description': '', 'services': ['lambda', 'sqs'], 'accounts': [ACCOUNT_A, ORG], 'regions': ['us-east-1'],
            'allowed_groups': [], 'watch_threshold_pct': 60, 'scan_enabled': True, **changes}


def test_no_workload_id_means_no_scope(registry, store):
    assert scope.for_request(approver_ctx(), None, store=store, registry=registry) is None
    assert scope.for_request(approver_ctx(), '', store=store, registry=registry) is None


def test_the_scope_names_the_workload_and_the_accounts_the_caller_may_use(registry, store):
    workload = store.create('sub-alice', payload())
    found = scope.for_request(ctx_for('sub-bob', ('team-a',)), workload.workload_id, store=store, registry=registry)
    assert isinstance(found, WorkloadScope) and found.name == 'Checkout' and found.services == ('lambda', 'sqs')
    assert found.regions == ('us-east-1',) and set(found.accounts_in_scope) == {ACCOUNT_A}
    approver = scope.for_request(approver_ctx(), workload.workload_id, store=store, registry=registry)
    assert set(approver.accounts_in_scope) == {ACCOUNT_A, MEMBER_1, MEMBER_2}


def test_the_virtual_workload_is_a_scope_over_everything_the_caller_may_use(registry, store):
    found = scope.for_request(ctx_for('sub-bob', ('team-a',)), 'all', store=store, registry=registry)
    assert found.workload_id == 'all' and 'self' in found.accounts_in_scope and ACCOUNT_B not in found.accounts_in_scope


def test_unknown_and_hidden_workloads_give_the_same_not_found(registry, store):
    hidden = store.create('sub-alice', payload(name='Hidden', accounts=[ACCOUNT_B], allowed_groups=['team-b']))
    by_group = store.create('sub-alice', payload(name='Grouped', accounts=['*'], allowed_groups=['team-b']))
    outcomes = []
    for workload_id in (hidden.workload_id, by_group.workload_id, 'nothing-ab12'):
        with pytest.raises(WorkloadError) as caught:
            scope.for_request(ctx_for('sub-bob', ('team-a',)), workload_id, store=store, registry=registry)
        outcomes.append((caught.value.status, caught.value.code, caught.value.message, caught.value.fields))
    assert outcomes[0] == outcomes[1] == outcomes[2] == (404, 'workload_not_found', 'Workload not found', {})
    assert models.not_found().message == 'Workload not found'


def test_a_scan_resolver_builds_one_index_and_resolves_each_selector_once_per_pending_flag(registry, monkeypatch):
    from accounts import selection
    calls = []
    original = selection.resolve
    monkeypatch.setattr(selection, 'resolve', lambda *a, **k: (calls.append((a[2][0].value, k['include_pending'])), original(*a, **k))[1])
    resolver = scope.ScanResolver(registry, approver_ctx())

    first = resolver(None, ['*', ORG, ACCOUNT_A], include_pending=False)
    second = resolver(None, [ORG, ACCOUNT_A, '*'], include_pending=False)
    with_pending = resolver(None, [ORG], include_pending=True)

    assert set(first.ids) == set(second.ids) and {MEMBER_1, MEMBER_2} <= set(with_pending.ids)
    assert MEMBER_3 in with_pending.ids and MEMBER_3 not in first.ids
    assert Counter(calls) == Counter({('*', False): 1, (ORG, False): 1, (ACCOUNT_A, False): 1, (ORG, True): 1})
    assert registry.list_calls == 1


def test_a_scan_resolver_reports_unmatched_entries_in_every_call(registry):
    resolver = scope.ScanResolver(registry, approver_ctx())
    for _ in range(2):
        assert resolver(None, ['o-zzzzzzzzzz', 'self']).unmatched == ('o-zzzzzzzzzz',)
