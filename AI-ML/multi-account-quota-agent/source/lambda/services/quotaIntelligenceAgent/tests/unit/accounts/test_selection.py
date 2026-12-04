# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Selection grammar: parsing, expansion, order, status rules, the uniform refusal, the cap and the shared index."""

import pytest

from accounts import selection
from accounts.models import NOT_AVAILABLE_REASON, AccountNotFound, AccountView
from accounts.selection import MAX_SELECTORS, Resolution, Selector, build_index, parse_selector, parse_selectors, resolve
from .conftest import (APPROVER, MEMBER, ORG_A, ORG_B, OTHER_ID, OU_DEV, OU_PROD, OU_SUB, OUTSIDER, ROOT_A, SPOKE_ID,
                       CountingRegistry, member_item, register)

HUB = AccountView(account_id='self', alias='This account', regions=('us-east-1',))


def view(account_id, alias, *, org_id='', ou_path=(), status='active', source=''):
    return AccountView(account_id=account_id, alias=alias, role_arn=f'arn:aws:iam::{account_id}:role/R',
                       status=status, org_id=org_id, ou_id=ou_path[-1] if ou_path else (ROOT_A if org_id else ''),
                       ou_path=tuple(ou_path), source=source or ('org' if org_id else ''))


def registry_of(*views):
    return CountingRegistry([HUB, *views])


def ids(resolution):
    return list(resolution.account_ids)


# ------------------------------------------------------------------------------------------------- grammar

@pytest.mark.parametrize('text,kind,value', [
    ('', 'hub', 'self'), ('self', 'hub', 'self'), ('*', 'all', '*'), ('123456789012', 'account', '123456789012'),
    (ORG_A, 'org', ORG_A), (f'{ORG_A}/{OU_PROD}', 'ou', f'{ORG_A}/{OU_PROD}'),
    ('o-' + 'a' * 32, 'org', 'o-' + 'a' * 32),
])
def test_valid_forms_parse_to_their_kind(text, kind, value):
    parsed = parse_selector(text)
    assert (parsed.kind, parsed.value) == (kind, value)


def test_org_and_ou_selectors_carry_their_ids():
    parsed = parse_selector(f'{ORG_A}/{OU_PROD}')
    assert (parsed.org_id, parsed.ou_id) == (ORG_A, OU_PROD)
    assert parse_selector(ORG_A) == Selector('org', ORG_A, org_id=ORG_A)


@pytest.mark.parametrize('text', [
    'r-ab12',                                  # a root id is not a selector
    OU_PROD,                                   # OU ids are unique only inside one organization
    'O-ABCDE12345', 'SELF', f'{ORG_A}/OU-AB12-11111111',          # lower case only
    ' 123456789012', '123456789012 ', '1234 56789012', 'self\n', f'{ORG_A} /{OU_PROD}', '*\t',   # no whitespace
    'o-' + 'a' * 33, 'x' * 81, f'{ORG_A}/{"ou-ab12-" + "1" * 80}',
    '12345678901', '1234567890123', '12345678901a', 'o-short', f'{ORG_A}/', f'/{OU_PROD}', f'{ORG_A}/{OU_PROD}/x',
    f'{ORG_A}/r-ab12', '**', 'all', '١٢٣٤٥٦٧٨٩٠١٢',
    None, 123456789012, ['self'],
])
def test_invalid_forms_are_rejected(text):
    with pytest.raises(ValueError):
        parse_selector(text)


def test_eighty_characters_is_the_longest_accepted_text_and_it_must_still_be_a_selector():
    assert len(f'{ORG_A}/{OU_PROD}') < 80
    with pytest.raises(ValueError):
        parse_selector('o-' + 'a' * 78)              # 80 characters but not a valid organization id (32 at most)


def test_twenty_five_selectors_are_accepted_and_twenty_six_are_not():
    assert len(parse_selectors(['self'] * MAX_SELECTORS)) == MAX_SELECTORS
    with pytest.raises(ValueError, match='at most 25'):
        parse_selectors(['self'] * (MAX_SELECTORS + 1))
    assert len(parse_selectors(['*'] * 200, limit=200)) == 200          # the workload limit is a parameter


def test_the_error_names_the_entry_and_the_forms():
    with pytest.raises(ValueError) as caught:
        parse_selectors(['self', 'r-ab12'])
    assert str(caught.value) == ('accounts[1] must be an account ID, "self", "*", an organization ID (o-...) '
                                 'or an OU path (o-.../ou-...)')


# ------------------------------------------------------------------------------------------- expansion and order

def test_the_hub_selectors_resolve_to_self():
    registry = registry_of(view('222222222222', 'b'))
    assert ids(resolve(registry, None, parse_selectors(['', 'self']))) == ['self']


def test_star_is_the_hub_plus_every_active_or_errored_account_in_listing_order():
    registry = registry_of(
        view('333333333333', 'Beta'), view('222222222222', 'alpha'), view('444444444444', 'Gamma', status='error'),
        view('555555555555', 'Delta', org_id=ORG_A, ou_path=(OU_PROD,)))
    result = resolve(registry, None, parse_selectors(['*']))
    assert ids(result) == ['self', '222222222222', '333333333333', '555555555555', '444444444444']
    assert result.matched == 5 and result.truncated is False


def test_listing_order_is_alias_without_case_then_account_id():
    registry = registry_of(view('222222222222', 'bravo'), view('111111111111', 'Bravo'), view('333333333333', 'alpha'))
    assert ids(resolve(registry, None, parse_selectors(['*']))) == ['self', '333333333333', '111111111111', '222222222222']


def test_the_result_is_a_de_duplicated_union_in_one_order_whatever_the_selector_order():
    registry = registry_of(
        view('222222222222', 'a-two', org_id=ORG_A, ou_path=(OU_PROD,)),
        view('333333333333', 'b-three', org_id=ORG_A, ou_path=(OU_DEV,)),
        view('444444444444', 'c-four'))
    forward = resolve(registry, None, parse_selectors([f'{ORG_A}/{OU_DEV}', '444444444444', ORG_A, 'self', '444444444444']))
    backward = resolve(registry, None, parse_selectors(['self', '444444444444', ORG_A]))
    assert ids(forward) == ids(backward) == ['self', '222222222222', '333333333333', '444444444444']
    assert forward.matched == 4
    assert forward.per_selector == {f'{ORG_A}/{OU_DEV}': 1, '444444444444': 1, ORG_A: 2, 'self': 1}


def test_an_organization_selector_matches_only_that_organizations_members():
    registry = registry_of(
        view('222222222222', 'a', org_id=ORG_A, ou_path=(OU_PROD,)), view('333333333333', 'b', org_id=ORG_B, ou_path=(OU_PROD,)),
        view('444444444444', 'manual'))
    assert ids(resolve(registry, None, parse_selectors([ORG_A]))) == ['222222222222']
    assert ids(resolve(registry, None, parse_selectors([ORG_B]))) == ['333333333333']


def test_an_ou_selector_includes_descendants_and_two_organizations_never_mix():
    registry = registry_of(
        view('222222222222', 'direct', org_id=ORG_A, ou_path=(OU_PROD,)),
        view('333333333333', 'nested', org_id=ORG_A, ou_path=(OU_PROD, OU_SUB)),
        view('444444444444', 'other-ou', org_id=ORG_A, ou_path=(OU_DEV,)),
        view('555555555555', 'same-ou-id-elsewhere', org_id=ORG_B, ou_path=(OU_PROD,)),
        view('666666666666', 'under-root', org_id=ORG_A, ou_path=()))
    assert ids(resolve(registry, None, parse_selectors([f'{ORG_A}/{OU_PROD}']))) == ['222222222222', '333333333333']
    assert ids(resolve(registry, None, parse_selectors([f'{ORG_A}/{OU_SUB}']))) == ['333333333333']
    assert ids(resolve(registry, None, parse_selectors([f'{ORG_B}/{OU_PROD}']))) == ['555555555555']
    # a member directly under the root belongs to the organization but to no OU
    assert ids(resolve(registry, None, parse_selectors([ORG_A]))) == [
        '222222222222', '333333333333', '444444444444', '666666666666']


# ------------------------------------------------------------------------------------------------ status rules

@pytest.fixture
def mixed():
    return registry_of(
        view('222222222222', 'active', org_id=ORG_A, ou_path=(OU_PROD,)),
        view('333333333333', 'pending', org_id=ORG_A, ou_path=(OU_PROD,), status='pending_role'),
        view('444444444444', 'disabled', org_id=ORG_A, ou_path=(OU_PROD,), status='disabled'),
        view('555555555555', 'error', org_id=ORG_A, ou_path=(OU_PROD,), status='error'),
        view('666666666666', 'manual-pending', status='pending_role'))


@pytest.mark.parametrize('selector', ['*', ORG_A, f'{ORG_A}/{OU_PROD}'])
def test_pending_and_disabled_members_are_left_out_of_every_expansion(mixed, selector):
    found = set(ids(resolve(mixed, None, parse_selectors([selector]))))
    assert '222222222222' in found and '555555555555' in found
    assert not found & {'333333333333', '444444444444', '666666666666'}


@pytest.mark.parametrize('selector', ['*', ORG_A, f'{ORG_A}/{OU_PROD}'])
def test_include_pending_adds_pending_members_but_never_disabled_ones(mixed, selector):
    found = set(ids(resolve(mixed, None, parse_selectors([selector]), include_pending=True)))
    assert '333333333333' in found and '444444444444' not in found
    assert ('666666666666' in found) == (selector == '*')


def test_an_explicit_id_of_any_status_passes_through_so_the_factory_can_say_why(mixed):
    for account_id in ('333333333333', '444444444444', '666666666666'):
        assert ids(resolve(mixed, None, parse_selectors([account_id]))) == [account_id]


# ---------------------------------------------------------------------------------- the uniform refusal, no leak

@pytest.mark.parametrize('selector', ['999999999999', 'o-zzzzzzzzzz', f'o-zzzzzzzzzz/{OU_PROD}', f'{ORG_A}/ou-zz99-99999999'])
def test_a_selector_without_an_accessible_match_refuses_the_whole_request(selector):
    registry = registry_of(view('222222222222', 'visible', org_id=ORG_A, ou_path=(OU_PROD,)))
    with pytest.raises(AccountNotFound) as caught:
        resolve(registry, None, parse_selectors(['self', '222222222222', selector]))
    assert caught.value.reason == NOT_AVAILABLE_REASON and str(caught.value) == NOT_AVAILABLE_REASON


def test_the_refusal_is_the_same_for_an_unknown_organization_and_one_the_caller_may_not_use(aws, registry, orgs_on, put_item):
    put_item(member_item('222222222222', 'hidden', groups=('team-y',), org_name='Secret payroll'))
    messages = set()
    for selector in (ORG_A, f'{ORG_A}/{OU_PROD}', 'o-neverheard1', '222222222222'):
        with pytest.raises(AccountNotFound) as caught:
            resolve(registry, MEMBER, parse_selectors([selector]))
        messages.add((str(caught.value), caught.value.reason))
    assert messages == {(NOT_AVAILABLE_REASON, NOT_AVAILABLE_REASON)}
    assert 'Secret' not in str(caught.value) and ORG_A not in str(caught.value) and OU_PROD not in str(caught.value)


def test_expansions_intersect_what_the_caller_may_use(aws, registry, orgs_on, put_item):
    put_item(member_item('222222222222', 'team a one', groups=('team-a',)))
    put_item(member_item('333333333333', 'team a two', groups=('team-a',)))
    put_item(member_item('444444444444', 'team y', groups=('team-y',)))
    assert ids(resolve(registry, MEMBER, parse_selectors([ORG_A]))) == ['222222222222', '333333333333']
    assert ids(resolve(registry, OUTSIDER, parse_selectors(['*']))) == ['self']
    assert ids(resolve(registry, APPROVER, parse_selectors([ORG_A]))) == ['222222222222', '333333333333', '444444444444']
    with pytest.raises(AccountNotFound):
        resolve(registry, OUTSIDER, parse_selectors([ORG_A]))
    with pytest.raises(AccountNotFound):
        resolve(registry, MEMBER, parse_selectors(['444444444444']))


# ---------------------------------------------------------------------------------------------------- the cap

def test_a_cap_gives_matched_above_used_and_flags_truncation():
    registry = registry_of(*[view(f'{200000000000 + n}', f'acct{n:03d}', org_id=ORG_A, ou_path=(OU_PROD,)) for n in range(40)])
    result = resolve(registry, None, parse_selectors(['*']))
    assert len(result.account_ids) == 25 and result.matched == 41 and result.truncated is True
    assert result.account_ids[0] == 'self' and result.account_ids[1] == '200000000000'
    assert result.summary() == {'matched': 41, 'used': 25, 'truncated': True}


def test_the_default_cap_is_the_interactive_cap_of_twenty_five():
    assert selection.MAX_RESOLVED_ACCOUNTS == 25
    registry = registry_of(*[view(f'{300000000000 + n}', f'a{n:02d}') for n in range(30)])
    assert len(resolve(registry, None, parse_selectors(['*'])).account_ids) == 25


def test_without_a_cap_a_thousand_members_are_returned_for_the_scheduled_scan():
    registry = registry_of(*[view(f'{400000000000 + n}', f'a{n:04d}', org_id=ORG_A, ou_path=(OU_PROD,)) for n in range(1000)])
    result = resolve(registry, None, parse_selectors([ORG_A]), cap=None)
    assert len(result.account_ids) == 1000 and result.matched == 1000 and result.truncated is False


def test_a_cap_that_covers_everything_is_not_truncated():
    registry = registry_of(view('222222222222', 'a'))
    result = resolve(registry, None, parse_selectors(['*']), cap=2)
    assert result.truncated is False and result.summary() == {'matched': 2, 'used': 2, 'truncated': False}


def test_no_selectors_resolve_to_nothing_without_a_listing():
    registry = registry_of(view('222222222222', 'a'))
    result = resolve(registry, None, [])
    assert result == Resolution(account_ids=(), matched=0, truncated=False, per_selector={}) and registry.calls == 0


# ---------------------------------------------------------------------------------------------- the shared index

def test_one_index_serves_many_selectors_with_a_single_listing():
    registry = registry_of(*[view(f'{500000000000 + n}', f'a{n:03d}', org_id=ORG_A, ou_path=(OU_PROD,)) for n in range(50)])
    index = build_index(registry, None)
    assert registry.calls == 1
    for selector in ('*', ORG_A, f'{ORG_A}/{OU_PROD}', '500000000007', 'self'):
        resolve(registry, None, parse_selectors([selector]), index=index)
    assert registry.calls == 1
    resolve(registry, None, parse_selectors(['*']))                      # no index given: one listing of its own
    assert registry.calls == 2


def test_the_index_holds_every_accessible_id_and_only_expandable_members_in_the_maps():
    registry = registry_of(
        view('222222222222', 'a', org_id=ORG_A, ou_path=(OU_PROD, OU_SUB)),
        view('333333333333', 'p', org_id=ORG_A, ou_path=(OU_PROD,), status='pending_role'),
        view('444444444444', 'd', org_id=ORG_A, ou_path=(OU_PROD,), status='disabled'))
    index = build_index(registry, None)
    assert index.ids == {'self', '222222222222', '333333333333', '444444444444'}
    assert index.pending_ids == {'333333333333'}
    assert index.by_org == {ORG_A: ('222222222222',)}
    assert index.by_ou == {(ORG_A, OU_PROD): ('222222222222',), (ORG_A, OU_SUB): ('222222222222',)}
    assert index.views['333333333333'].status == 'pending_role'


def test_the_registry_wrapper_accepts_selector_objects_and_strings(aws, registry, orgs_on):
    register(registry)
    by_object = registry.resolve_selectors(APPROVER, parse_selectors(['*']))
    by_text = registry.resolve_selectors(APPROVER, ['*'])
    assert by_object == by_text and ids(by_text) == ['self', SPOKE_ID]
    assert registry.resolve_selectors(APPROVER, ['*'], cap=1).truncated is True


def test_an_unregistered_twelve_digit_id_is_refused_even_for_an_approver(aws, registry):
    with pytest.raises(AccountNotFound):
        registry.resolve_selectors(APPROVER, [OTHER_ID])
