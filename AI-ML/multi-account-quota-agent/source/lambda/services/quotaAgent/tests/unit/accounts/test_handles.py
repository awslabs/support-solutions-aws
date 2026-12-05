# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""A name that the deployment notes of the chat use reaches the account: alias, label, `…1234`, the last four digits.

On a deployed stack, with the notes printing an organization member as `<organization> / Root (…1234)`, the tools answered
ACCOUNT_ACCESS_ERROR for exactly that text although the account was active and verified: they took only 12-digit IDs and a few
selectors. Everything here is about the one rule that fixes it and the invariants that must survive it: a name is looked up
among the accounts the caller may use, it names an account only when it fits exactly one of them, and a name that fits none
is the same refusal as an unknown ID, whether the account does not exist or belongs to someone else.
"""

import pytest

from accounts import selection
from accounts.factory import ClientFactory
from accounts.models import NOT_AVAILABLE_REASON, AccountNotFound, AmbiguousHandle
from accounts.registry import build_directory_summary
from agent.prompts import AccountLabel, build_deployment_notes
from .conftest import APPROVER, MEMBER, OU_DEV, OU_PROD, OUTSIDER, SELF, FakeSts, ORG_A, make_ctx, member_item, register, orgs_on  # noqa: F401

TEAM_A, TEAM_B = '222222222222', '333333333333'
M_PROD, M_ROOT, M_DEV = '930000000001', '930000000002', '930000000003'
TWIN_ONE, TWIN_TWO = '444400001111', '444400004444'
VIEWER_OF_ONE_TWIN = make_ctx('twin-viewer', ['twin-one'])


@pytest.fixture
def fleet(registry, put_item, put_org, orgs_on):
    """The hub, two accounts registered by hand, three members of an organization and two accounts that share an alias."""
    put_org(ORG_A, 'Acme', {OU_PROD: 'Production', OU_DEV: 'Development'})
    register(registry, TEAM_A, 'Team A prod', allowed_groups=['team-a'])
    register(registry, TEAM_B, 'Team B prod', allowed_groups=['team-b'])
    register(registry, TWIN_ONE, 'Twin', allowed_groups=['twin-one'])
    register(registry, TWIN_TWO, 'Twin', allowed_groups=['team-a'])
    put_item(member_item(M_PROD, 'AWS name of prod', org_id=ORG_A, ou_path=(OU_PROD,), groups=('team-a',)))
    put_item(member_item(M_ROOT, 'AWS name of root', org_id=ORG_A, ou_path=(), groups=('team-a',)))
    put_item(member_item(M_DEV, 'AWS name of dev', org_id=ORG_A, ou_path=(OU_DEV,), groups=('team-b',)))
    return registry


def resolves_to(registry, ctx, text):
    return registry.resolve_handle(ctx, text)


class TestHandleForms:
    @pytest.mark.parametrize('text, expected', [
        ('Team A prod', TEAM_A), ('team a PROD', TEAM_A), ('  Team A prod  ', TEAM_A),                    # the alias, any case
        ('Team A prod (…2222)', TEAM_A), ('team a prod (…2222)', TEAM_A),                                  # the label of the notes
        ('…2222', TEAM_A), ('...2222', TEAM_A), ('2222', TEAM_A),                                          # the last digits
        ('This account', SELF), ('This account (account_id: self)', SELF),
        (f'Acme / {OU_PROD} (…0001)', M_PROD), ('Acme / Root (…0002)', M_ROOT), ('acme / root (…0002)', M_ROOT),
        ('AWS name of prod', M_PROD),                                                                      # the alias of a member
        ('…0003', M_DEV), ('0003', M_DEV),
        ('account (…0001)', M_PROD), ('Account (…2222)', TEAM_A),                                          # how the notes write an unnamed account
    ])
    def test_every_form_names_the_account(self, fleet, text, expected):
        assert resolves_to(fleet, APPROVER, text) == expected

    def test_the_label_is_preferred_to_the_alias_and_the_alias_to_the_digits(self, fleet, put_item):
        put_item(member_item('930000000009', '2222', org_id=ORG_A, ou_path=()))               # an alias that looks like digits
        assert resolves_to(fleet, APPROVER, '2222') == '930000000009'                          # the alias wins over the suffix
        assert resolves_to(fleet, APPROVER, '…2222') == TEAM_A                                 # the marked form is the suffix

    def test_an_id_and_self_are_not_handles(self, fleet):
        with pytest.raises(AccountNotFound):
            resolves_to(fleet, APPROVER, '999988887777')            # an unknown 12-digit id is unknown, not looked up as a name

    @pytest.mark.parametrize('text', ['', '   ', None, 5, ['x'], 'x' * 500, 'bad\x00name'])
    def test_text_that_cannot_be_a_name_is_unknown(self, fleet, text):
        with pytest.raises(AccountNotFound) as caught:
            resolves_to(fleet, APPROVER, text)
        assert caught.value.reason == NOT_AVAILABLE_REASON and not isinstance(caught.value, AmbiguousHandle)


class TestUnknownEqualsForbidden:
    def refusal(self, registry, ctx, text):
        with pytest.raises(AccountNotFound) as caught:
            registry.resolve_handle(ctx, text)
        return type(caught.value), caught.value.reason

    @pytest.mark.parametrize('forbidden', ['Team B prod', 'Team B prod (…3333)', '…3333', '3333',
                                           f'Acme / {OU_DEV} (…0003)', 'AWS name of dev', '…0003'])
    def test_a_viewer_gets_the_refusal_of_an_unknown_name_for_an_account_they_may_not_use(self, fleet, forbidden):
        unknown = self.refusal(fleet, MEMBER, 'No such account at all')
        assert self.refusal(fleet, MEMBER, forbidden) == unknown == (AccountNotFound, NOT_AVAILABLE_REASON)

    def test_a_viewer_reaches_what_they_may_use_in_the_same_words(self, fleet):
        assert resolves_to(fleet, MEMBER, f'Acme / {OU_PROD} (…0001)') == M_PROD
        assert resolves_to(fleet, MEMBER, 'Team A prod (…2222)') == TEAM_A
        assert resolves_to(fleet, MEMBER, 'This account') == SELF

    def test_someone_who_may_use_nothing_but_the_hub_reaches_nothing_else(self, fleet):
        for text in ('Team A prod', '…0001', 'Acme / Root (…0002)', '2222'):
            assert self.refusal(fleet, OUTSIDER, text) == (AccountNotFound, NOT_AVAILABLE_REASON)
        assert resolves_to(fleet, OUTSIDER, 'This account') == SELF

    def test_a_suffix_that_fits_an_account_they_may_not_use_as_well_is_unique_for_them_and_ambiguous_for_the_approver(
            self, fleet, put_item):
        put_item(member_item('000000009999', 'other', org_id=ORG_A, groups=('team-z',)))
        put_item(member_item('111111119999', 'another', org_id=ORG_A, groups=('team-a',)))
        assert resolves_to(fleet, MEMBER, '9999') == '111111119999'                  # the other one is not theirs: no ambiguity
        with pytest.raises(AmbiguousHandle):
            resolves_to(fleet, APPROVER, '9999')

    def test_nothing_in_a_refusal_depends_on_whether_the_name_exists_elsewhere(self, fleet):
        names = ['Team B prod', 'Totally unknown', f'Acme / {OU_DEV} (…0003)', f'Acme / {OU_DEV} (…0404)']
        assert len({self.refusal(fleet, MEMBER, name) for name in names}) == 1


class TestAmbiguity:
    def test_two_accounts_with_one_alias_are_ambiguous_and_listed_as_the_notes_write_them(self, fleet):
        with pytest.raises(AmbiguousHandle) as caught:
            resolves_to(fleet, APPROVER, 'Twin')
        error = caught.value
        assert isinstance(error, AccountNotFound) and error.account_id == 'Twin'
        assert error.candidates == (('Twin (…1111)', TWIN_ONE), ('Twin (…4444)', TWIN_TWO))
        assert error.reason == (f'More than one account you can use fits "Twin": Twin (…1111): {TWIN_ONE}; '
                                f'Twin (…4444): {TWIN_TWO}. Use the account ID.')

    def test_the_label_tells_them_apart(self, fleet):
        assert resolves_to(fleet, APPROVER, 'Twin (…1111)') == TWIN_ONE
        assert resolves_to(fleet, APPROVER, 'Twin (…4444)') == TWIN_TWO

    def test_a_suffix_shared_by_two_accounts_is_ambiguous_and_the_ids_resolve_it(self, fleet, registry):
        register(registry, '000000008888', 'Left', allowed_groups=['team-a'])
        register(registry, '222222228888', 'Right', allowed_groups=['team-a'])
        for text in ('…8888', '8888'):
            with pytest.raises(AmbiguousHandle) as caught:
                resolves_to(fleet, APPROVER, text)
            assert caught.value.candidates == (('Left (…8888)', '000000008888'), ('Right (…8888)', '222222228888'))
        assert resolves_to(fleet, APPROVER, 'Right (…8888)') == '222222228888'

    def test_two_accounts_with_the_same_alias_and_digits_cannot_be_told_apart_by_their_label_and_say_so(self, fleet, registry):
        register(registry, '000000005555', 'Same', allowed_groups=['team-a'])
        register(registry, '333333335555', 'Same', allowed_groups=['team-a'])
        with pytest.raises(AmbiguousHandle) as caught:
            resolves_to(fleet, APPROVER, 'Same (…5555)')
        assert {account for _, account in caught.value.candidates} == {'000000005555', '333333335555'}

    def test_a_viewer_who_may_use_one_of_two_twins_reaches_it_and_is_not_told_about_the_other(self, fleet):
        assert resolves_to(fleet, VIEWER_OF_ONE_TWIN, 'Twin') == TWIN_ONE

    def test_a_long_candidate_list_is_cut(self, registry):
        for number in range(8):
            register(registry, f'55550000000{number}', 'Many', allowed_groups=['team-a'])
        with pytest.raises(AmbiguousHandle) as caught:
            registry.resolve_handle(APPROVER, 'Many')
        assert len(caught.value.candidates) == 8 and caught.value.reason.endswith('; and 3 more. Use the account ID.')


class TestSelectionGrammar:
    def test_a_handle_is_a_selector_only_when_the_caller_allows_it(self):
        with pytest.raises(ValueError):
            selection.parse_selector('Team A prod (…2222)')
        parsed = selection.parse_selector('  Team A prod (…2222) ', allow_handles=True)
        assert (parsed.kind, parsed.value) == ('handle', 'Team A prod (…2222)')

    def test_the_grammar_still_wins_over_a_handle(self):
        assert selection.parse_selector('*', allow_handles=True).kind == 'all'
        assert selection.parse_selector('o-aaaaaaaaaa', allow_handles=True).kind == 'org'
        assert selection.parse_selector('', allow_handles=True).kind == 'hub'

    @pytest.mark.parametrize('text', ['   ', 'x' * 161, 'a\nb', None, 7])
    def test_text_that_cannot_name_an_account_stays_a_syntax_error(self, text):
        with pytest.raises(ValueError):
            selection.parse_selector(text, allow_handles=True)

    def test_a_list_of_selectors_can_mix_ids_organizations_and_names(self, fleet):
        parsed = selection.parse_selectors([TEAM_A, ORG_A, 'Team B prod (…3333)', 'self'], allow_handles=True)
        resolution = selection.resolve(fleet, APPROVER, parsed, cap=None)
        assert set(resolution.account_ids) == {TEAM_A, M_PROD, M_ROOT, M_DEV, TEAM_B, SELF}

    def test_the_api_grammar_is_unchanged(self):
        with pytest.raises(ValueError) as caught:
            selection.parse_selectors(['Team A prod'])
        assert str(caught.value) == f'accounts[0] {selection.SYNTAX_MESSAGE}'

    def test_a_name_selector_with_no_accessible_match_fails_the_whole_resolution_like_an_unknown_id(self, fleet):
        parsed = selection.parse_selectors([TEAM_A, 'Team B prod'], allow_handles=True)
        with pytest.raises(AccountNotFound):
            selection.resolve(fleet, MEMBER, parsed, cap=None)


class TestTheClientFactory:
    @pytest.fixture
    def factory(self, fleet, clock):
        return ClientFactory(registry=fleet, sts_client=FakeSts(clock), clock=clock, audit=lambda *a: None)

    def test_resolve_takes_a_label_exactly_as_the_notes_print_it(self, factory):
        view, region = factory.resolve(f'Acme / {OU_PROD} (…0001)', '', APPROVER)
        assert view.account_id == M_PROD and region == 'us-east-1'

    def test_resolve_takes_the_alias(self, factory):
        assert factory.resolve('Team A prod', '', MEMBER)[0].account_id == TEAM_A

    def test_resolve_refuses_a_name_of_an_account_the_caller_may_not_use_like_an_unknown_id(self, factory):
        with pytest.raises(AccountNotFound) as hidden:
            factory.resolve('Team B prod (…3333)', '', MEMBER)
        with pytest.raises(AccountNotFound) as unknown:
            factory.resolve('999988887777', '', MEMBER)
        assert hidden.value.reason == unknown.value.reason == NOT_AVAILABLE_REASON

    def test_ids_and_the_hub_address_are_not_looked_up(self, factory):
        assert factory.resolve('', '', MEMBER)[0].is_hub and factory.resolve('self', '', MEMBER)[0].is_hub
        assert factory.resolve(TEAM_A, '', MEMBER)[0].alias == 'Team A prod'

    def test_resolve_reports_an_ambiguous_name_with_the_candidates(self, factory):
        with pytest.raises(AmbiguousHandle):
            factory.resolve('Twin', '', APPROVER)

    def test_a_registry_without_names_keeps_the_old_refusal(self, clock):
        class Bare:
            default_region = 'us-east-1'

            def add_removal_listener(self, listener):
                pass

            def get(self, ctx, account_id):
                raise AccountNotFound(account_id)

        with pytest.raises(AccountNotFound):
            ClientFactory(registry=Bare(), clock=clock).resolve('Team A prod', '', APPROVER)


class TestTheNotesAndTheToolsAgree:
    """The notes print a label; the tool must read the same label back. Compared on the structured labels and on the text."""

    def notes_for(self, registry, ctx, limit=20):
        directory = registry.directory_summary(ctx, label_limit=limit)
        return directory, build_deployment_notes('us-east-1', [], False, directory=directory)

    @pytest.mark.parametrize('ctx, expected', [
        (APPROVER, {SELF, TEAM_A, TEAM_B, TWIN_ONE, TWIN_TWO, M_PROD, M_ROOT, M_DEV}),
        (MEMBER, {SELF, TEAM_A, TWIN_TWO, M_PROD, M_ROOT}),
        (OUTSIDER, {SELF}),
    ], ids=['approver', 'member', 'outsider'])
    def test_every_label_in_the_notes_names_exactly_the_account_it_is_printed_for(self, fleet, ctx, expected):
        directory, notes = self.notes_for(fleet, ctx)
        assert directory.listing_complete
        printed = {}
        for alias, account_id in directory.labels:
            label = AccountLabel(alias, account_id).render()
            assert label in notes, label                          # the label is in the text of the notes exactly as it is read back
            printed[account_id] = label
        assert set(printed) == expected
        assert len(set(printed.values())) == len(printed)         # no two accounts of this fleet are printed alike
        for account_id, label in printed.items():
            assert fleet.resolve_handle(ctx, label) == account_id, label

    def test_the_selected_accounts_line_uses_labels_that_resolve_too(self, fleet):
        directory = fleet.directory_summary(APPROVER, label_limit=20)
        notes = build_deployment_notes('us-east-1', [], False, directory=directory, selected_accounts=[M_PROD, '800000000007'])
        assert f'Acme / {OU_PROD} (…0001), account (…0007).' in notes
        assert fleet.resolve_handle(APPROVER, f'Acme / {OU_PROD} (…0001)') == M_PROD

    def test_the_labels_of_the_notes_are_the_labels_the_registry_computes(self, fleet):
        views = fleet.list_accessible(APPROVER)
        labels = fleet.labels_for(views)
        directory = build_directory_summary(views, fleet._directory_for(views), 20)
        for alias, account_id in directory.labels:
            assert labels[account_id] == AccountLabel(alias, account_id).render()

    def test_an_organization_member_is_labelled_by_the_organization_and_where_it_sits_never_by_its_own_name(self, fleet):
        labels = fleet.labels_for(fleet.list_accessible(APPROVER))
        assert labels[M_PROD] == f'Acme / {OU_PROD} (…0001)' and labels[M_ROOT] == 'Acme / Root (…0002)'
        assert 'AWS name' not in ' '.join(labels.values())

    def test_a_fleet_too_big_for_the_list_still_prints_labels_that_resolve_for_the_individual_accounts(self, fleet):
        directory, notes = self.notes_for(fleet, APPROVER, limit=3)
        assert not directory.listing_complete
        for alias, account_id in directory.labels:
            if account_id == SELF or account_id in (TWIN_ONE, TWIN_TWO):
                continue
            assert AccountLabel(alias, account_id).render() in notes
            assert fleet.resolve_handle(APPROVER, AccountLabel(alias, account_id).render()) == account_id
