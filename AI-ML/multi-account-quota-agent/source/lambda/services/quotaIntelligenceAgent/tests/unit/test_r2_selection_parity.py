# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The real account selection against an independent reference implementation.

The account selection grammar (docs/ORGANIZATIONS.md, Selecting accounts) is implemented twice on purpose: `accounts.selection`
and `tests/unit/workloads/selection_fake.py`, which was written first, from the description of the grammar alone. Any
difference between the two is an ambiguity in that description or a bug. These tests run both on the same inputs.
"""

import itertools

import pytest

from accounts import selection as real
from accounts.models import AccountNotFound
from tests.unit.workloads import selection_fake as oracle
from tests.unit.workloads.helpers import ACCOUNT_A, ACCOUNT_B, ACCOUNT_C, OU_DEV, OU_PROD, account, approver_ctx, ctx_for
from tests.unit.workloads.selection_fake import FakeRegistry

ORG = 'o-abcde12345'
OTHER_ORG = 'o-zzzzz99999'
OU_TOP = 'ou-ab12-00000000'
MEMBER = {name: f'{index:012d}' for index, name in enumerate(
    ('prod_active', 'prod_error', 'prod_pending', 'prod_disabled', 'dev_active', 'other_org', 'team_b_member'), start=1)}


def fleet():
    return [
        account(ACCOUNT_A, 'Alpha', groups=('team-a',)),
        account(ACCOUNT_B, 'bravo', groups=('team-b',)),
        account(ACCOUNT_C, 'Charlie'),
        account(MEMBER['prod_active'], 'Zulu prod', groups=('team-a',), org=ORG, ou_path=(OU_TOP, OU_PROD)),
        account(MEMBER['prod_error'], 'Yankee prod', groups=('team-a',), org=ORG, ou_path=(OU_TOP, OU_PROD), status='error'),
        account(MEMBER['prod_pending'], 'X-ray prod', groups=('team-a',), org=ORG, ou_path=(OU_TOP, OU_PROD),
                status='pending_role'),
        account(MEMBER['prod_disabled'], 'Whiskey prod', groups=('team-a',), org=ORG, ou_path=(OU_TOP, OU_PROD),
                status='disabled'),
        account(MEMBER['dev_active'], 'Victor dev', groups=('team-a',), org=ORG, ou_path=(OU_TOP, OU_DEV)),
        account(MEMBER['other_org'], 'Uniform other', groups=('team-a',), org=OTHER_ORG, ou_path=(OU_PROD,)),
        account(MEMBER['team_b_member'], 'Tango b', groups=('team-b',), org=ORG, ou_path=(OU_TOP, OU_PROD)),
    ]


CALLERS = {'approver': approver_ctx(), 'team_a': ctx_for('sub-a', ('team-a',)), 'stranger': ctx_for('sub-x', ())}

SYNTAX_CASES = [
    '', 'self', '*', ACCOUNT_A, '12345678901', '1234567890123', ORG, f'{ORG}/{OU_PROD}', f'{ORG}/', f'/{OU_PROD}',
    f'{ORG}/ou-ab-11111111', f'{ORG}/{OU_PROD}/extra', 'O-ABCDE12345', ORG.upper(), 'r-ab12', OU_PROD, ' self', 'self ',
    'self\n', ACCOUNT_A + '\n', 'a b', '*' * 2, 'o-' + 'a' * 32, 'o-' + 'a' * 33, 'o-short', 'x' * 80, 'x' * 81,
    f'{ORG}/{OU_PROD}'.replace('-', '_'), 'SELF', 'Self', '\t*',
]


@pytest.mark.parametrize('text', SYNTAX_CASES)
def test_both_parsers_accept_and_reject_the_same_strings(text):
    outcomes = []
    for parse in (real.parse_selector, oracle.parse_selector):
        try:
            outcomes.append(('ok', parse(text)))
        except ValueError:
            outcomes.append(('error', None))
    assert outcomes[0] == outcomes[1], text


def test_parse_selectors_agrees_on_the_limit_and_names_the_failing_entry():
    for values in (['*'] * 25, ['*'] * 26, ['*', 'bad'], ['self', ACCOUNT_A, 'o-bad']):
        results = []
        for parse in (real.parse_selectors, oracle.parse_selectors):
            try:
                results.append(('ok', parse(values)))
            except ValueError as exc:
                results.append(('error', str(exc)))
        assert results[0] == results[1], values


SELECTOR_SETS = [
    ['self'], ['*'], [ACCOUNT_A], [ACCOUNT_A, ACCOUNT_B], [ACCOUNT_B, ACCOUNT_A, 'self'], [ORG], [f'{ORG}/{OU_PROD}'],
    [f'{ORG}/{OU_DEV}'], [f'{ORG}/{OU_TOP}'], [OTHER_ORG], [ORG, ACCOUNT_A], ['*', ORG, f'{ORG}/{OU_PROD}'],
    [MEMBER['prod_pending']], [MEMBER['prod_disabled']], [f'{ORG}/{OU_PROD}', f'{ORG}/{OU_DEV}'],
    ['o-nonexistent1'], [f'{ORG}/ou-zz99-99999999'], ['999999999999'], [ACCOUNT_A, '999999999999'],
]


@pytest.mark.parametrize('caller', sorted(CALLERS))
@pytest.mark.parametrize('cap', [None, 1, 2, 3, 25])
@pytest.mark.parametrize('include_pending', [False, True])
@pytest.mark.parametrize('selectors', SELECTOR_SETS, ids=lambda s: '+'.join(s)[:60])
def test_resolve_gives_the_same_resolution_or_the_same_refusal(caller, cap, include_pending, selectors):
    registry = FakeRegistry(fleet())
    ctx = CALLERS[caller]
    answers = []
    for module in (real, oracle):
        try:
            resolution = module.resolve(registry, ctx, module.parse_selectors(selectors), cap=cap,
                                        include_pending=include_pending)
            answers.append(('ok', resolution))
        except AccountNotFound:
            answers.append(('not_found', None))
    assert answers[0] == answers[1]


def test_both_build_the_same_index_for_every_caller():
    for name, ctx in CALLERS.items():
        registry = FakeRegistry(fleet())
        mine, theirs = real.build_index(registry, ctx), oracle.build_index(registry, ctx)
        assert mine.ids == theirs.ids and mine.pending_ids == theirs.pending_ids, name
        assert mine.by_org == theirs.by_org and mine.by_ou == theirs.by_ou, name


def test_the_hub_is_first_and_the_rest_follow_alias_without_case_then_id():
    registry = FakeRegistry(fleet())
    resolution = real.resolve(registry, CALLERS['approver'], real.parse_selectors(['*']), cap=None)
    assert resolution.account_ids[0] == 'self'
    names = {v.account_id: (v.alias.lower(), v.account_id) for v in fleet()}
    rest = [names[i] for i in resolution.account_ids[1:]]
    assert rest == sorted(rest)


def test_one_index_serves_many_selectors_with_one_listing_call():
    registry = FakeRegistry(fleet())
    ctx = CALLERS['approver']
    index = real.build_index(registry, ctx)
    for selectors in itertools.islice(SELECTOR_SETS, 8):
        try:
            real.resolve(registry, ctx, real.parse_selectors(selectors), index=index)
        except AccountNotFound:
            pass
    assert registry.list_calls == 1
