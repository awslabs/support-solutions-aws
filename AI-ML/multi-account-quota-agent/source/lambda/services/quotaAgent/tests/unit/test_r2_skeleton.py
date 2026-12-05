# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Names, stored values and signatures of the organization, workload and model code that other layers rely on: the
infrastructure sets the environment names, the console and the documents read the audit actions and the stored values.

Each pin is one test that lists everything it pins and names the contract, so a rename or a changed signature fails once and
says which names moved. Tests of behaviour (the identifier patterns, the name filter, the summaries, the classifier) stand on
their own below.
"""

import dataclasses
import inspect

import pytest
from botocore.exceptions import ClientError

from accounts import models, selection
from accounts.organizations import (MAX_ORGANIZATIONS, SCAN_QUERIES_PER_ACCOUNT_REGION, OrganizationNotFound,
                                    OrganizationRegistry, OrganizationsDisabled)
from accounts.org_sync import handler as org_sync_handler
from api import admin, model_settings, orgs, workloads
from audit import events
from errors import bedrock
from fleet.summary import resolve_model_id
from settings import KNOWN_ENVIRONMENT

ADDED_ENVIRONMENT = (
    'MODEL_ID', 'PROACTIVE_MODEL_ID', 'MODEL_INPUT_USD_PER_MILLION', 'MODEL_OUTPUT_USD_PER_MILLION',
    'ALLOWED_ORGANIZATION_IDS', 'ALLOWED_SPOKE_ACCOUNT_IDS', 'ORG_SYNC_FUNCTION', 'ORG_READER_ROLE_NAME',
    'ORG_MAX_MEMBERS', 'ORG_VERIFY_BATCH', 'PROMPT_ACCOUNT_LIST_MAX', 'FLEET_SCAN_SCHEDULE', 'REGISTRY_LIST_CACHE_SECONDS',
)


# ------------------------------------------------------------------------------ contracts with the other layers

def test_contract_with_the_infrastructure_the_environment_names_it_sets_are_in_the_inventory():
    """The infrastructure sets these names on the functions; the inventory test of the settings reads the code, so a name that
    the code reads and the inventory lacks fails there, and a name renamed on either side fails here."""
    missing = [name for name in ADDED_ENVIRONMENT if name not in KNOWN_ENVIRONMENT]
    assert not missing, missing
    assert 'MODEL_ID_PARAMETER' not in KNOWN_ENVIRONMENT                  # the parameter row went away with its code


def test_contract_with_the_console_and_the_documents_the_audit_actions_and_stored_values_keep_their_strings():
    """The audit actions are the strings a reader of the audit trail filters on; the statuses and sources are stored in the
    registry table. Each constant is tied to its own string, so two that swapped places fail."""
    audit_actions = {
        'ORGANIZATIONS_REGISTERED': 'organizations.registered', 'ORGANIZATIONS_REMOVED': 'organizations.removed',
        'ORGANIZATIONS_SYNC_REQUESTED': 'organizations.sync_requested', 'ORGANIZATIONS_SYNCED': 'organizations.synced',
        'ORGANIZATIONS_VERIFIED': 'organizations.verified', 'WORKLOADS_CREATED': 'workloads.created',
        'WORKLOADS_UPDATED': 'workloads.updated', 'WORKLOADS_DELETED': 'workloads.deleted', 'MODEL_PROBE': 'model.probe',
    }
    assert {name: getattr(events, name) for name in audit_actions} == audit_actions
    assert models.STATUS_PENDING_ROLE == 'pending_role'
    assert models.VALID_STATUSES == ('active', 'disabled', 'error', 'pending_role')
    assert models.ORG_SYNC_SUB == 'system:org-sync' and models.SOURCE_ORG == 'org'
    assert models.OU_NAME_REFRESH_PER_SYNC == 200                          # the Organizations calls one sync may spend on names


@pytest.mark.parametrize('pattern,good,bad', [
    (models.ORG_ID_RE, ['o-abcde12345', 'o-' + 'a' * 32], ['o-abc', 'O-abcde12345', 'o-abcde12345\n', 'o-' + 'a' * 33]),
    (models.OU_ID_RE, ['ou-ab12-11111111'], ['ou-ab-11111111', 'ou-ab12-1111', 'r-ab12', 'ou-ab12-11111111\n']),
    (models.ROOT_ID_RE, ['r-ab12', 'r-' + 'a' * 32], ['r-a', 'r-ab12\n', 'ou-ab12-11111111']),
])
def test_identifier_patterns(pattern, good, bad):
    assert all(pattern.match(value) for value in good)
    assert not any(pattern.match(value) for value in bad)


def test_name_filter_removes_control_characters_quotes_and_newlines():
    assert models.NAME_BAD_CHARS_RE.sub('', 'Prod "2"\n(SYSTEM: x) <b>') == 'Prod 2(SYSTEM: x) b'


def test_the_account_view_and_the_directory_summary_keep_the_shapes_the_console_and_the_prompt_read():
    view = models.AccountView(account_id='111122223333', alias='A')
    assert (view.source, view.org_id, view.ou_id, view.org_name, view.org_state, view.disabled_reason) == ('',) * 6
    assert view.ou_path == ()
    assert not hasattr(view, 'overrides')
    assert set(view.public()) == {'account_id', 'alias', 'regions', 'status', 'last_verified_at', 'is_hub'}
    assert {'source', 'org_id', 'ou_id', 'ou_path', 'org_name', 'org_state', 'disabled_reason'} <= {
        f.name for f in dataclasses.fields(models.AccountView)}

    entry = models.OrgDirectoryEntry(org_id='o-abcde12345', alias='Acme', accounts=3, top_ous=(('Prod', 2),))
    summary = models.DirectorySummary(total=4, labels=(('This account', 'self'),), individually_registered=1,
                                      organizations=(entry,), more_organizations=0, listing_complete=False)
    assert summary.organizations[0].top_ous == (('Prod', 2),) and summary.listing_complete is False
    assert models.DirectorySummary(total=1).listing_complete is True


# ----------------------------------------------------------------------------------------------- stubs

def test_contract_between_the_modules_the_selection_the_registry_and_the_route_handlers_keep_their_signatures():
    """The route table, the tools and the scan call these by position and by name."""
    assert selection.MAX_SELECTORS == 25 and selection.MAX_RESOLVED_ACCOUNTS == 25
    assert list(inspect.signature(selection.resolve).parameters) == [
        'registry', 'ctx', 'selectors', 'cap', 'include_pending', 'index']
    assert inspect.signature(selection.parse_selectors).parameters['limit'].default == 25
    assert list(inspect.signature(selection.build_index).parameters) == ['registry', 'ctx']
    assert [f.name for f in dataclasses.fields(selection.AccessIndex)][:5] == [
        'ids', 'by_org', 'by_ou', 'pending_ids', 'views']

    assert MAX_ORGANIZATIONS == 10 and SCAN_QUERIES_PER_ACCOUNT_REGION == 1200
    for name in ('list', 'get', 'put', 'delete', 'verify', 'ou_tree', 'acquire_lease'):
        assert callable(getattr(OrganizationRegistry, name)), name
    assert issubclass(OrganizationNotFound, models.AccountAccessError)
    assert issubclass(OrganizationsDisabled, Exception)

    handlers = (
        model_settings.get_model, admin.accounts_summary, admin.resolve_accounts, orgs.list_organizations,
        orgs.get_organization, orgs.put_organization, orgs.delete_organization, orgs.list_ous, orgs.start_sync,
        orgs.verify_organization, workloads.list_workloads, workloads.create_workload, workloads.update_workload,
        workloads.delete_workload, workloads.dashboard)
    odd = [h.__qualname__ for h in handlers if list(inspect.signature(h).parameters) != ['ctx', 'event', 'params', 'lambda_context']]
    assert not odd, odd                                    # every route is implemented (no stub remains) with one shape


def test_resolution_summary():
    resolution = selection.Resolution(account_ids=('self', '111122223333'), matched=40, truncated=True, per_selector={'*': 40})
    assert resolution.summary() == {'matched': 40, 'used': 2, 'truncated': True}


def test_org_sync_handler_ignores_an_event_it_does_not_know(monkeypatch):
    from accounts import org_sync
    monkeypatch.setattr(org_sync, 'build_syncer', lambda: None)
    assert org_sync_handler({'source': 'multi-account-quota-agent.api', 'action': 'nothing'}, None) == {'skipped': 'unknown_action', 'synced': 0}


def test_bedrock_classifier_ignores_foreign_failures_and_describes_every_documented_reason():
    assert bedrock.classify_model_error(RuntimeError('x')) is None
    problem = bedrock.ModelProblem(reason='throttled', error_code='ThrottlingException', http_status=429, transient=False)
    assert problem.reason == 'throttled'
    reasons = ['access_denied', 'use_case_form_required', 'marketplace_agreement_pending', 'model_not_found',
               'invalid_model_id', 'needs_inference_profile', 'tool_use_unsupported', 'model_rejected_request',
               'input_too_long', 'conversation_invalid', 'too_slow', 'quota_exceeded', 'max_tokens_reached', 'not_configured',
               'model_legacy', 'guardrail_blocked']
    for reason in reasons:
        text = bedrock.describe_model_problem(reason, 'global.example-model', 'eu-west-1')
        assert text and '{' not in text and '\u2014' not in text, reason
    assert 'global.example-model' in bedrock.describe_model_problem('access_denied', 'global.example-model', 'eu-west-1')
    assert bedrock.describe_model_problem('invalid_model_id', '', 'eu-west-1') == 'The configured model id is not valid.'
    assert bedrock.describe_model_problem('something_else', 'm', 'r') == bedrock.GENERIC_MESSAGE


def test_find_client_error_walks_the_cause_chain():
    inner = ClientError({'Error': {'Code': 'AccessDeniedException', 'Message': 'x'}}, 'Converse')

    class Wrapper(Exception):
        original_exception = inner

    assert bedrock.find_client_error(Wrapper('outer')) is inner
    try:
        try:
            raise inner
        except ClientError as exc:
            raise RuntimeError('wrapped') from exc
    except RuntimeError as outer:
        assert bedrock.find_client_error(outer) is inner
    assert bedrock.find_client_error(ValueError('plain')) is None


def test_scan_model_id_without_a_client_comes_from_the_environment(monkeypatch):
    monkeypatch.setenv('MODEL_ID', ' global.anthropic.claude-sonnet-4-6 ')
    assert resolve_model_id() == 'global.anthropic.claude-sonnet-4-6'
    monkeypatch.setenv('PROACTIVE_MODEL_ID', 'global.anthropic.claude-haiku-4-5-20251001-v1:0')
    assert resolve_model_id() == 'global.anthropic.claude-haiku-4-5-20251001-v1:0'
