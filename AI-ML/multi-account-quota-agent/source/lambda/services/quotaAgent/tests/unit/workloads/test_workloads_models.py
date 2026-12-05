# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Workload validation, ids, the scope hash and the API shape."""

import pytest

from workloads import models
from workloads.models import Workload, WorkloadError, validate_payload

BASE = {'name': 'Checkout production', 'services': ['lambda', 'dynamodb'], 'accounts': ['self']}


def invalid(body, **kwargs):
    with pytest.raises(WorkloadError) as caught:
        validate_payload(body, **kwargs)
    assert caught.value.status == 400 and caught.value.code == 'invalid_workload'
    return caught.value.fields


def test_a_minimal_body_is_valid_and_gets_the_defaults():
    assert validate_payload(BASE) == {
        'name': 'Checkout production', 'description': '', 'services': ['lambda', 'dynamodb'], 'accounts': ['self'],
        'regions': [], 'allowed_groups': [], 'watch_threshold_pct': 60, 'scan_enabled': True}


def test_the_limits_are_the_documented_constants():
    assert (models.MAX_WORKLOADS, models.MAX_SERVICES, models.MAX_ACCOUNT_ENTRIES, models.MAX_REGIONS,
            models.MAX_GROUPS, models.WATCH_MIN, models.WATCH_MAX, models.WATCH_DEFAULT) == (50, 60, 200, 30, 20, 50, 79, 60)
    assert (models.MAX_ROWS_STORED, models.MAX_ROWS_PER_ACCOUNT, models.MAX_BY_ACCOUNT_STORED,
            models.MAX_ROWS_RESPONSE, models.MAX_LATEST_BYTES, models.MAX_SUMMARY_BYTES) == (1500, 5, 1500, 200, 350_000, 100_000)


@pytest.mark.parametrize('name', ['A', 'Checkout - production', 'team.a (prod)+eu', 'x' * 64, 'a@b:c/d_e'])
def test_valid_names(name):
    assert validate_payload({**BASE, 'name': name})['name'] == name


@pytest.mark.parametrize('name', ['', ' ', '-lead', '_lead', 'x' * 65, 'tab\tname', 'new\nline', 'café', 'a;b', None, 7])
def test_invalid_names(name):
    assert 'name' in invalid({**BASE, 'name': name})


def test_the_reserved_name_all_accounts_is_refused_in_any_case():
    assert invalid({**BASE, 'name': 'all ACCOUNTS'})['name'] == 'is reserved'


def test_a_name_is_trimmed():
    assert validate_payload({**BASE, 'name': '  Payments  '})['name'] == 'Payments'


def test_description_rules():
    assert validate_payload({**BASE, 'description': 'x' * 300})['description'] == 'x' * 300
    assert 'description' in invalid({**BASE, 'description': 'x' * 301})
    assert 'description' in invalid({**BASE, 'description': 'two\nlines'})
    assert 'description' in invalid({**BASE, 'description': 5})


def test_services_sixty_is_the_limit_and_duplicates_drop_in_order():
    sixty = [f'svc{i}' for i in range(60)]
    assert validate_payload({**BASE, 'services': sixty})['services'] == sixty
    assert 'services' in invalid({**BASE, 'services': sixty + ['svc60']})
    assert validate_payload({**BASE, 'services': ['b', 'a', 'b']})['services'] == ['b', 'a']


@pytest.mark.parametrize('services', [[], ['a/b'], ['x' * 65], [1], 'ec2', ['bad code'], ['näme'], ['']])
def test_invalid_services(services):
    fields = invalid({**BASE, 'services': services})
    assert 'services' in fields


def test_service_codes_are_trimmed():
    assert validate_payload({**BASE, 'services': [' ec2 ', 'ec2']})['services'] == ['ec2']


def test_a_well_formed_code_that_is_not_in_any_list_is_valid():
    assert validate_payload({**BASE, 'services': ['mediapackage-vod', 'Some.New_service-1']})['services'][0] == 'mediapackage-vod'


def test_services_and_accounts_are_required():
    fields = invalid({'name': 'x'})
    assert fields['services'] == 'is required' and fields['accounts'] == 'is required'


def test_accounts_two_hundred_is_the_limit_and_the_grammar_error_names_the_position():
    entries = [f'{i:012d}' for i in range(200)]
    assert validate_payload({**BASE, 'accounts': entries})['accounts'] == entries
    assert 'at most 200' in invalid({**BASE, 'accounts': entries + ['000000000200']})['accounts']
    message = invalid({**BASE, 'accounts': ['self', '12345', '*']})['accounts']
    assert message.startswith('accounts[1] ') and '"self", "*"' in message and 'o-.../ou-...' in message


@pytest.mark.parametrize('entry', ['r-ab12', 'ou-ab12-11111111', 'O-ABCDE12345', ' self', 'self ', '*\n', 'x' * 81,
                                   'o-abcde12345/ou-ab12', 'o-abcde12345/', 'o-short'])
def test_selector_syntax_that_is_refused(entry):
    assert 'accounts' in invalid({**BASE, 'accounts': [entry]})


@pytest.mark.parametrize('entry', ['self', '*', '210987654321', 'o-abcde12345', 'o-abcde12345/ou-ab12-11111111'])
def test_selector_forms_that_are_accepted(entry):
    assert validate_payload({**BASE, 'accounts': [entry]})['accounts'] == [entry]


def test_the_empty_hub_selector_is_stored_as_self_and_duplicates_drop():
    assert validate_payload({**BASE, 'accounts': ['', 'self', '*', '*']})['accounts'] == ['self', '*']


def test_regions_thirty_is_the_limit_and_names_must_be_regions():
    regions = [f'xx-region-{i}' for i in range(30)]
    regions = [r.replace('region', 'east') for r in regions]
    assert len(validate_payload({**BASE, 'regions': regions})['regions']) == 30
    assert 'regions' in invalid({**BASE, 'regions': regions + ['xx-east-30']})
    assert 'regions' in invalid({**BASE, 'regions': ['US-EAST-1']})
    assert 'regions' in invalid({**BASE, 'regions': ['nowhere']})
    assert validate_payload({**BASE, 'regions': ['us-gov-west-1', 'eu-central-1', 'eu-central-1']})['regions'] == [
        'us-gov-west-1', 'eu-central-1']


def test_groups_twenty_is_the_limit_and_names_follow_the_cognito_pattern():
    groups = [f'team-{i}' for i in range(20)]
    assert validate_payload({**BASE, 'allowed_groups': groups})['allowed_groups'] == groups
    assert 'allowed_groups' in invalid({**BASE, 'allowed_groups': groups + ['team-20']})
    assert 'allowed_groups' in invalid({**BASE, 'allowed_groups': ['has space']})
    assert 'allowed_groups' in invalid({**BASE, 'allowed_groups': ['x' * 129]})


@pytest.mark.parametrize('level, ok', [(49, False), (50, True), (79, True), (80, False), (60, True), (0, False)])
def test_the_watch_level_is_50_to_79(level, ok):
    if ok:
        assert validate_payload({**BASE, 'watch_threshold_pct': level})['watch_threshold_pct'] == level
    else:
        assert 'watch_threshold_pct' in invalid({**BASE, 'watch_threshold_pct': level})


@pytest.mark.parametrize('value', [True, False, 60.0, '60', None])
def test_a_bool_or_a_non_integer_is_not_a_watch_level(value):
    assert 'watch_threshold_pct' in invalid({**BASE, 'watch_threshold_pct': value})


def test_scan_enabled_must_be_a_bool():
    assert validate_payload({**BASE, 'scan_enabled': False})['scan_enabled'] is False
    assert 'scan_enabled' in invalid({**BASE, 'scan_enabled': 'yes'})
    assert 'scan_enabled' in invalid({**BASE, 'scan_enabled': 1})


@pytest.mark.parametrize('key', ['type', 'template', 'kind', 'workload_id', 'owner'])
def test_a_workload_type_or_template_or_any_other_unknown_key_is_refused(key):
    assert invalid({**BASE, key: 'web-application'})[key] == 'not supported'


def test_all_field_errors_come_back_together():
    fields = invalid({'name': '', 'services': [], 'accounts': 'self', 'regions': 'x', 'type': 'web'})
    assert set(fields) >= {'name', 'services', 'accounts', 'regions', 'type'}


def test_a_body_that_is_not_an_object_is_refused():
    for body in ([], 'text', None, 7):
        assert 'body' in invalid(body)


def test_revision_is_required_on_update_and_refused_on_create():
    assert invalid(BASE, is_update=True)['revision'] == 'is required'
    assert validate_payload({**BASE, 'revision': 3}, is_update=True)['revision'] == 3
    assert 'revision' in invalid({**BASE, 'revision': 3})
    for revision in (True, '3', 1.5, -1):
        assert 'revision' in invalid({**BASE, 'revision': revision}, is_update=True)


def test_the_virtual_workload_takes_only_two_settings_and_the_revision():
    assert validate_payload({'scan_enabled': False, 'revision': 0}, virtual=True) == {'scan_enabled': False, 'revision': 0}
    assert validate_payload({'watch_threshold_pct': 55, 'revision': 2}, virtual=True) == {
        'watch_threshold_pct': 55, 'revision': 2}
    assert invalid({'name': 'x', 'scan_enabled': True, 'revision': 0}, virtual=True)['name'] == 'not supported'
    assert invalid({'services': ['ec2'], 'revision': 0}, virtual=True)['services'] == 'not supported'
    assert 'revision' in invalid({'scan_enabled': True}, virtual=True)
    assert 'scan_enabled' in invalid({'revision': 0}, virtual=True)
    assert 'watch_threshold_pct' in invalid({'watch_threshold_pct': 90, 'revision': 0}, virtual=True)


# ------------------------------------------------------------------------------------------------------ ids

def fixed(token):
    return lambda n: token


@pytest.mark.parametrize('name, expected', [
    ('Checkout - production', 'checkout-production-ab12'), ('A', 'a-ab12'), ('Team.A (prod)+eu', 'team-a-prod-eu-ab12'),
    ('x' * 64, 'x' * 30 + '-ab12'), ('a' * 29 + ' b', 'a' * 29 + '-ab12'), ('Pay  --  ments', 'pay-ments-ab12')])
def test_workload_id_is_a_slug_of_the_name_plus_four_hex_digits(name, expected):
    assert models.new_workload_id(name, fixed('ab12')) == expected
    assert models.WORKLOAD_ID_RE.match(expected)


@pytest.mark.parametrize('name', ['()', '@:/+', '', '---'])
def test_a_name_without_a_usable_character_gets_the_fallback_slug(name):
    assert models.new_workload_id(name, fixed('ab12')) == 'wl-ab12'


def test_generated_ids_match_the_id_pattern_and_new_cannot():
    for name in ('Checkout', 'x' * 64, 'A-B_C'):
        assert models.WORKLOAD_ID_RE.match(models.new_workload_id(name))
    assert models.WORKLOAD_ID_RE.match('all') and not models.WORKLOAD_ID_RE.match('new')
    for bad in ('wl-ab1', 'wl-ab12\n', 'WL-ab12', '-wl-ab12', 'wl-ABCD', 'a' * 40 + '-ab12'):
        assert not models.WORKLOAD_ID_RE.match(bad), bad


# ----------------------------------------------------------------------------------------- hash and shapes

def make(**changes):
    values = dict(workload_id='checkout-ab12', name='Checkout', description='d', services=('lambda', 'sqs'),
                  accounts=('self', 'o-abcde12345'), regions=('us-east-1',), allowed_groups=('team-a',),
                  watch_threshold_pct=60, scan_enabled=True, revision=3, created_at='2026-10-13T08:00:00Z',
                  created_by='sub-alice', updated_at='2026-10-13T09:00:00Z', updated_by='sub-alice')
    values.update(changes)
    return Workload(**values)


def test_scope_hash_changes_with_the_scope_only():
    base = make().scope_hash()
    assert len(base) == 16 and all(c in '0123456789abcdef' for c in base)
    assert make(name='Other', description='x', allowed_groups=(), scan_enabled=False, revision=9).scope_hash() == base
    for changed in (make(services=('lambda',)), make(accounts=('self',)), make(regions=()), make(watch_threshold_pct=61)):
        assert changed.scope_hash() != base


def test_an_item_round_trips_and_numbers_come_back_as_ints():
    from decimal import Decimal
    workload = make()
    item = workload.to_item()
    assert item['pk'] == 'WORKLOAD' and item['sk'] == 'W#checkout-ab12' and 'ttl' not in item
    assert item['schema_version'] == 1 and item['services'] == ['lambda', 'sqs']
    stored = {**item, 'revision': Decimal('3'), 'watch_threshold_pct': Decimal('60')}
    assert Workload.from_item(stored) == workload


def test_viewers_never_receive_selectors_groups_or_editor_subs():
    workload = make()
    approver = workload.public(True)
    assert approver['accounts'] == ['self', 'o-abcde12345'] and approver['allowed_groups'] == ['team-a']
    assert approver['created_by'] == 'sub-alice' and 'accounts_visible' not in approver
    viewer = workload.public(False, accounts_visible=4)
    assert viewer['accounts'] == [] and viewer['accounts_visible'] == 4 and viewer['accounts_all'] is False
    assert not {'allowed_groups', 'created_by', 'updated_by'} & set(viewer)
    assert make(accounts=('*',)).public(False)['accounts_all'] is True


def test_the_virtual_workload_uses_the_default_services_and_the_override():
    from catalog import default_service_codes
    base = models.virtual_all()
    assert base.workload_id == 'all' and base.virtual and base.name == 'All accounts'
    assert base.accounts == ('*',) and base.regions == () and base.services == tuple(default_service_codes())
    assert (base.scan_enabled, base.watch_threshold_pct, base.revision) == (True, 60, 0)
    changed = models.virtual_all({'scan_enabled': False, 'watch_threshold_pct': 55, 'revision': 2})
    assert (changed.scan_enabled, changed.watch_threshold_pct, changed.revision) == (False, 55, 2)


def test_changed_fields_lists_documented_fields_in_order():
    assert models.changed_fields(make(), make(name='N', services=('sqs',), scan_enabled=False)) == [
        'name', 'services', 'scan_enabled']
    assert models.changed_fields(make(), make(revision=9, updated_by='x')) == []


def test_the_chat_line_names_the_workload_services_count_and_regions_without_an_account_id():
    from workloads.models import WorkloadScope
    scope = WorkloadScope('checkout-ab12', 'Checkout', ('lambda', 'sqs'), ('self', '210987654321', '555566667777'), ())
    line = scope.prompt_line()
    assert line.startswith('The user is working on the workload "Checkout" (id checkout-ab12): services lambda, sqs; '
                           '3 accounts in scope; Regions each account\'s own Regions. ')
    assert 'workload_overview' in line and '210987654321' not in line and '\n' not in line
    many = WorkloadScope('w-ab12', 'W', tuple(f's{i}' for i in range(25)), (), ('us-east-1', 'eu-west-1'))
    assert 'and 5 more' in many.prompt_line() and 'Regions us-east-1, eu-west-1.' in many.prompt_line()
