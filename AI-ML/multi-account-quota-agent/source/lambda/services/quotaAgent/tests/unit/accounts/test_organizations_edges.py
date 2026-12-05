# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Paths of the organization registry that only a concurrent writer, a failing store or a long result reaches."""

import json
import logging

import pytest
from botocore.exceptions import ClientError

from accounts.organizations import OrganizationDeleting, OrganizationUnavailable
from .conftest import APPROVER, SSM_PREFIX, member_item, org_body

ORG_IDS = [f'o-{letter * 10}' for letter in 'abcde']


def param_of(org):
    return f'{SSM_PREFIX}/accounts/{org.org_id}/external-id'


def whole_table(aws):
    return json.dumps(aws.ddb.Table('qs-state').scan()['Items'], default=str)


def client_error(code, operation):
    return ClientError({'Error': {'Code': code, 'Message': 'x'}}, operation)


class OneItemPages:
    """A table that answers with one item per page, which is what DynamoDB does for a result larger than a page. Behind a
    filter a page can even be empty while there is more to read."""

    def __init__(self, table):
        self._table = table
        self.queries = 0

    def query(self, **kwargs):
        self.queries += 1
        return self._table.query(**{**kwargs, 'Limit': 1})

    def __getattr__(self, name):
        return getattr(self._table, name)


class FailingDelete:
    """The table of a registry whose delete_item fails."""

    def __init__(self, table):
        self._table = table

    def delete_item(self, **kwargs):
        raise client_error('InternalServerError', 'DeleteItem')

    def __getattr__(self, name):
        return getattr(self._table, name)


@pytest.fixture
def one_item_pages(orgs, aws, monkeypatch):
    pages = OneItemPages(aws.ddb.Table('qs-state'))
    monkeypatch.setattr(orgs.accounts, 'table', lambda: pages)
    return pages


class TestReadingInPages:
    def test_every_organization_is_listed_when_the_table_answers_one_item_at_a_time(self, orgs, aws, one_item_pages):
        table = aws.ddb.Table('qs-state')
        for org_id in ORG_IDS:
            table.put_item(Item={'pk': 'REGISTRY', 'sk': f'ORG#{org_id}', 'org_id': org_id})
        table.put_item(Item={'pk': 'REGISTRY', 'sk': 'ACCOUNT#730000000000', 'account_id': '730000000000'})

        listed = orgs.list_items()

        assert sorted(item['org_id'] for item in listed) == ORG_IDS
        assert one_item_pages.queries >= len(ORG_IDS)

    def test_every_member_of_an_organization_is_found_when_the_pages_behind_the_filter_come_back_empty(self, orgs, org, put_item,
                                                                                                         one_item_pages):
        for n in range(3):
            put_item(member_item(f'73000000000{n}', f'mine {n}', org_id=org.org_id))
        for n in range(3, 6):
            put_item(member_item(f'73000000000{n}', f'theirs {n}', org_id=ORG_IDS[0]))

        members = orgs.load_members(org.org_id)

        assert sorted(members) == ['730000000000', '730000000001', '730000000002']
        assert one_item_pages.queries >= 6

    def test_a_parameter_still_named_by_a_late_item_is_still_named(self, orgs, put_item, one_item_pages):
        shared = f'{SSM_PREFIX}/accounts/{ORG_IDS[0]}/external-id'
        for n in range(4):
            put_item(member_item(f'73000000000{n}', f'other {n}', org_id=ORG_IDS[1],
                                 external_id_param=f'{SSM_PREFIX}/accounts/{ORG_IDS[1]}/external-id'))
        put_item(member_item('730000000009', 'last', org_id=ORG_IDS[0], external_id_param=shared))

        assert orgs._parameter_still_named(shared) is True
        assert orgs._parameter_still_named(f'{SSM_PREFIX}/accounts/{ORG_IDS[2]}/external-id') is False


class TestAWriterThatArrivesInTheMiddle:
    def test_a_registration_that_meets_a_removal_between_its_read_and_its_write_is_refused_and_changes_nothing(self, orgs, org,
                                                                                                              aws, monkeypatch):
        created = orgs.put(APPROVER, org.org_id, **org_body(org))
        before = orgs.get_item(org.org_id)
        read = orgs.get_item
        reads = []

        def read_then_the_removal_marks_it(org_id, **kwargs):
            item = read(org_id, **kwargs)
            if not reads:
                reads.append(org_id)
                aws.ddb.Table('qs-state').update_item(
                    Key={'pk': 'REGISTRY', 'sk': f'ORG#{org_id}'}, UpdateExpression='SET deleting = :t',
                    ExpressionAttributeValues={':t': True})
            return item

        monkeypatch.setattr(orgs, 'get_item', read_then_the_removal_marks_it)

        with pytest.raises(OrganizationDeleting):
            orgs.put(APPROVER, org.org_id, **org_body(org, alias='Renamed', default_allowed_groups=['team-z']))

        monkeypatch.setattr(orgs, 'get_item', read)
        stored = orgs.get_item(org.org_id)
        assert stored['alias'] == before['alias'] == 'Acme' and stored['updated_at'] == before['updated_at']
        assert stored['default_allowed_groups'] == before['default_allowed_groups'] == ['team-a']
        value = aws.ssm.get_parameter(Name=param_of(org), WithDecryption=True)['Parameter']['Value']
        assert value == created.external_id                                                  # the secret was not touched

    def test_a_registration_that_loses_the_create_to_another_writer_does_not_write_the_secret(self, orgs, org, aws, monkeypatch):
        winner = orgs.put(APPROVER, org.org_id, **org_body(org))
        read = orgs.get_item
        reads = []

        def not_there_yet(org_id, **kwargs):
            if not reads:
                reads.append(org_id)
                return None                                    # the read that decides between create and update
            return read(org_id, **kwargs)

        monkeypatch.setattr(orgs, 'get_item', not_there_yet)

        loser = orgs.put(APPROVER, org.org_id, **org_body(org, alias='Second'))

        assert loser.created is False and loser.external_id is None
        value = aws.ssm.get_parameter(Name=param_of(org), WithDecryption=True)['Parameter']['Value']
        assert value == winner.external_id and loser.organization['alias'] == 'Second'


class TestAFailureThatCannotBeUndone:
    def test_a_registration_whose_undo_fails_says_so_in_the_log_and_the_next_try_repairs_it(self, orgs, org, aws, monkeypatch, caplog):
        denied = client_error('AccessDeniedException', 'PutParameter')
        ssm = orgs._ssm()
        real_put = ssm.put_parameter

        def fail(**kwargs):
            raise denied

        monkeypatch.setattr(ssm, 'put_parameter', fail)
        real_table = orgs.accounts.table
        monkeypatch.setattr(orgs.accounts, 'table', lambda: FailingDelete(real_table()))

        with caplog.at_level(logging.ERROR, logger='accounts.organizations'):
            with pytest.raises(OrganizationUnavailable):
                orgs.put(APPROVER, org.org_id, **org_body(org))

        assert 'Could not undo the registration of an organization' in caplog.text
        assert orgs.get_item(org.org_id) is not None                          # the item stayed: there was nothing to delete it with

        monkeypatch.setattr(ssm, 'put_parameter', real_put)
        monkeypatch.setattr(orgs.accounts, 'table', real_table)
        repaired = orgs.put(APPROVER, org.org_id, **org_body(org))
        assert repaired.created is False and repaired.external_id
        value = aws.ssm.get_parameter(Name=param_of(org), WithDecryption=True)['Parameter']['Value']
        assert value == repaired.external_id

    def test_the_text_of_the_failure_never_reaches_the_caller(self, orgs, org, aws, monkeypatch):
        def fail(**kwargs):
            raise ClientError({'Error': {'Code': 'AccessDeniedException', 'Message': 'secret internal detail'}}, 'PutParameter')

        monkeypatch.setattr(orgs._ssm(), 'put_parameter', fail)

        with pytest.raises(OrganizationUnavailable) as caught:
            orgs.put(APPROVER, org.org_id, **org_body(org))

        assert 'secret' not in str(caught.value) and 'AccessDenied' not in str(caught.value)


class TestARemovalThatMeetsAMissingSecret:
    def test_a_parameter_that_is_already_gone_does_not_stop_the_removal(self, orgs, org, aws):
        orgs.put(APPROVER, org.org_id, **org_body(org))
        aws.ssm.delete_parameter(Name=param_of(org))

        outcome = orgs.delete_detailed(APPROVER, org.org_id)

        assert outcome.members_affected == 0 and outcome.external_id_retained is False
        assert whole_table(aws) == '[]'

    def test_any_other_failure_to_delete_the_parameter_is_not_hidden(self, orgs, org, aws, monkeypatch):
        orgs.put(APPROVER, org.org_id, **org_body(org))

        def fail(**kwargs):
            raise client_error('AccessDeniedException', 'DeleteParameter')

        monkeypatch.setattr(orgs._ssm(), 'delete_parameter', fail)

        with pytest.raises(ClientError):
            orgs.delete_detailed(APPROVER, org.org_id)
