# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Fixtures for the account registry and client factory tests (moto DynamoDB and SSM, stubbed STS)."""

import contextvars
from datetime import datetime, timezone
from types import SimpleNamespace

import boto3
import pytest
from moto import mock_aws

HUB_ID = '111111111111'  # the hub's real account id
SELF = 'self'  # how the hub is addressed and listed
SPOKE_ID = '222222222222'
OTHER_ID = '333333333333'
SSM_PREFIX = '/multi-account-quota-agent/test'

_ACTOR = contextvars.ContextVar('test_actor', default=None)


def make_ctx(sub='user-1', groups=(), correlation_id='corr-0001'):
    return SimpleNamespace(actor=SimpleNamespace(sub=sub, groups=tuple(groups)), correlation_id=correlation_id)


APPROVER = make_ctx('approver-1', ['quota-approvers'])
MEMBER = make_ctx('member-1', ['team-a'])
OUTSIDER = make_ctx('outsider-1', ['team-z'])


class FakeClock:
    def __init__(self, now=1_000_000.0):
        self.now = now

    def __call__(self):
        return self.now


class FakeSts:
    """Records assume_role calls; credentials expire `lifetime` seconds after the fake clock."""

    def __init__(self, clock, lifetime=3600, fail_with=None):
        self.clock = clock
        self.lifetime = lifetime
        self.fail_with = fail_with
        self.calls = []

    def assume_role(self, **kwargs):
        self.calls.append(kwargs)
        if self.fail_with is not None:
            raise self.fail_with
        n = len(self.calls)
        return {'Credentials': {
            'AccessKeyId': f'ASIAFAKE{n:04d}', 'SecretAccessKey': 'secret', 'SessionToken': 'token',
            'Expiration': datetime.fromtimestamp(self.clock.now + self.lifetime, tz=timezone.utc)}}

    def get_caller_identity(self):
        return {'Account': HUB_ID, 'Arn': f'arn:aws:sts::{HUB_ID}:assumed-role/MultiAccountQuotaAgentRole/fn'}


@pytest.fixture(autouse=True)
def env(monkeypatch):
    for k, v in {'HUB_ACCOUNT_ID': HUB_ID, 'DEFAULT_REGION': 'us-east-1', 'STATE_TABLE': 'qs-state',
                 'SSM_PREFIX': SSM_PREFIX, 'SPOKE_ROLE_NAME': 'MultiAccountQuotaAgentSpokeRole',
                 'AWS_DEFAULT_REGION': 'us-east-1', 'AWS_REGION': 'us-east-1',
                 'REGISTRY_CACHE_SECONDS': '0'}.items():
        monkeypatch.setenv(k, v)
    monkeypatch.delenv('SPOKE_TEMPLATE_URL', raising=False)
    monkeypatch.delenv('HUB_AGENT_ROLE_ARN', raising=False)
    monkeypatch.delenv('INCREASE_APPROVER_GROUP', raising=False)


@pytest.fixture
def aws():
    with mock_aws():
        ddb = boto3.resource('dynamodb', region_name='us-east-1')
        ddb.create_table(TableName='qs-state', BillingMode='PAY_PER_REQUEST',
                         KeySchema=[{'AttributeName': 'pk', 'KeyType': 'HASH'}, {'AttributeName': 'sk', 'KeyType': 'RANGE'}],
                         AttributeDefinitions=[{'AttributeName': 'pk', 'AttributeType': 'S'},
                                               {'AttributeName': 'sk', 'AttributeType': 'S'}])
        yield SimpleNamespace(ddb=ddb, ssm=boto3.client('ssm', region_name='us-east-1'))


@pytest.fixture
def clock():
    return FakeClock()


@pytest.fixture
def registry(aws, clock):
    from accounts.registry import AccountRegistry
    return AccountRegistry(clock=clock, sts_client=FakeSts(clock))


@pytest.fixture
def actor(monkeypatch):
    """Set the 'current request context' the factory reads. Tests pick the actor per call."""
    def use(ctx):
        monkeypatch.setattr('accounts.authz.current_context', lambda: ctx)
    return use


def register(registry, account_id=SPOKE_ID, alias='Spoke', **kwargs):
    kwargs.setdefault('regions', ['us-east-1', 'eu-west-1'])
    kwargs.setdefault('allowed_groups', ['team-a'])
    return registry.register(APPROVER, account_id, alias=alias, **kwargs)


# -- organization members --------------------------------------------------------------------------

ORG_A = 'o-aaaaaaaaaa'
ORG_B = 'o-bbbbbbbbbb'
OU_PROD = 'ou-ab12-11111111'
OU_DEV = 'ou-ab12-22222222'
OU_SUB = 'ou-ab12-33333333'
ROOT_A = 'r-ab12'


def member_item(account_id, alias='Member', *, org_id=ORG_A, ou_path=(OU_PROD,), status='active', source='org',
                groups=('team-a',), org_name='', org_state='ACTIVE', regions=('us-east-1',), **extra):
    """The stored form of an ACCOUNT item written by an organization sync (manual items have no source)."""
    item = {
        'pk': 'REGISTRY', 'sk': f'ACCOUNT#{account_id}', 'account_id': account_id, 'alias': alias,
        'role_arn': f'arn:aws:iam::{account_id}:role/MultiAccountQuotaAgentSpokeRole',
        'external_id_param': f'{SSM_PREFIX}/accounts/{org_id}/external-id', 'regions': list(regions),
        'allowed_groups': list(groups), 'status': status, 'tags': {}, 'created_at': '2026-10-01T00:00:00Z',
        'created_by': 'system:org-sync', 'last_verified_at': '' if status == 'pending_role' else '2026-10-01T00:00:00Z',
        'last_error': '', 'schema_version': 2, 'org_id': org_id, 'ou_id': ou_path[-1] if ou_path else ROOT_A,
        'ou_path': list(ou_path), 'org_name': org_name or alias, 'org_state': org_state,
    }
    if source:
        item['source'] = source
    item.update(extra)
    return item


@pytest.fixture
def put_item(aws):
    def put(item):
        aws.ddb.Table('qs-state').put_item(Item=item)
        return item
    return put


@pytest.fixture
def put_org(aws):
    """Store an ORG item (alias only) and optionally its OU tree, the way the organization registry does."""
    from accounts.models import encode_ou_tree

    def put(org_id=ORG_A, alias='Acme', ous=None):
        table = aws.ddb.Table('qs-state')
        table.put_item(Item={'pk': 'REGISTRY', 'sk': f'ORG#{org_id}', 'org_id': org_id, 'alias': alias})
        if ous:
            blob, _ = encode_ou_tree([{'id': i, 'name': n, 'parent': ROOT_A, 'depth': 1} for i, n in ous.items()])
            table.put_item(Item={'pk': 'REGISTRY', 'sk': f'ORGOU#{org_id}', 'org_id': org_id, 'tree': blob})
    return put


@pytest.fixture
def orgs_on(monkeypatch):
    """Organizations switched on for both example organizations."""
    monkeypatch.setenv('ALLOWED_ORGANIZATION_IDS', f'{ORG_A},{ORG_B}')


class CountingRegistry:
    """A registry fake that counts list_accessible calls and serves a fixed list of views."""

    def __init__(self, views):
        self.views = list(views)
        self.calls = 0

    def list_accessible(self, ctx):
        self.calls += 1
        return list(self.views)


# -- a moto AWS organization: three nested OU levels and 28 member accounts -------------------------

class FakeOrganization:
    """Helpers over moto's Organizations: the ids of the tree and a few ways to change it."""

    def __init__(self, client, counts=(4, 3, 4, 3, 14)):
        self.client = client
        organization = client.create_organization(FeatureSet='ALL')['Organization']
        self.org_id = organization['Id']
        self.management_id = '123456789012'
        self.root_id = client.list_roots()['Roots'][0]['Id']
        self.prod = self.make_ou(self.root_id, 'Production')
        self.dev = self.make_ou(self.root_id, 'Development')
        self.payments = self.make_ou(self.prod, 'Payments')
        self.deep = self.make_ou(self.payments, 'Deep')
        self.accounts = {}                     # account id -> parent id
        for parent, count in zip((self.prod, self.dev, self.payments, self.deep, self.root_id), counts):
            for _ in range(count):
                self.add_account(parent)

    def make_ou(self, parent, name):
        return self.client.create_organizational_unit(ParentId=parent, Name=name)['OrganizationalUnit']['Id']

    def add_account(self, parent=None, name=None):
        number = len(self.accounts)
        status = self.client.create_account(AccountName=name or f'member {number:02d}', Email=f'm{number}@example.com')
        account_id = self.client.describe_create_account_status(
            CreateAccountRequestId=status['CreateAccountStatus']['Id'])['CreateAccountStatus']['AccountId']
        if parent and parent != self.root_id:
            self.client.move_account(AccountId=account_id, SourceParentId=self.root_id, DestinationParentId=parent)
        self.accounts[account_id] = parent or self.root_id
        return account_id

    def move(self, account_id, parent):
        self.client.move_account(AccountId=account_id, SourceParentId=self.accounts[account_id], DestinationParentId=parent)
        self.accounts[account_id] = parent

    def under(self, parent):
        return sorted(a for a, p in self.accounts.items() if p == parent)

    def suspend(self, account_id):
        self.client.close_account(AccountId=account_id)

    def set_state(self, account_id, state):
        """Set a state moto cannot reach through its API (PENDING_CLOSURE)."""
        from moto.organizations.models import organizations_backends
        backend = organizations_backends[self.management_id]['aws']
        account = next(a for a in backend.accounts if a.id == account_id)
        account.status = account.state = state

    def forget(self, account_id):
        """Remove an account from the organization, as a departure."""
        self.client.remove_account_from_organization(AccountId=account_id)
        self.accounts.pop(account_id, None)


@pytest.fixture
def org(aws):
    return FakeOrganization(boto3.client('organizations', region_name='us-east-1'))


class ClientSession:
    """A stand-in for boto3.session.Session whose client() hands back a prepared Organizations client."""

    def __init__(self, client):
        self._client = client
        self.requests = []

    def __call__(self):
        return self

    def client(self, service, **kwargs):
        self.requests.append((service, kwargs))
        return self._client


@pytest.fixture
def org_on(org, monkeypatch):
    """Organizations switched on for the moto organization, and the hub being its management account."""
    monkeypatch.setenv('ALLOWED_ORGANIZATION_IDS', org.org_id)
    monkeypatch.setenv('ORG_READER_ROLE_NAME', 'MultiAccountQuotaAgentOrgReaderRole')
    return org


@pytest.fixture
def orgs(aws, registry, org_on):
    """An OrganizationRegistry on the moto table, SSM and Organizations. Discovery talks to the moto organization."""
    from accounts.organizations import OrganizationRegistry
    session = ClientSession(org_on.client)
    registry_of_orgs = OrganizationRegistry(registry=registry, session_factory=session)
    registry_of_orgs.session = session
    return registry_of_orgs


def org_body(org, **overrides):
    """A complete PUT body for the moto organization (hub-direct discovery)."""
    body = {'alias': 'Acme', 'discovery_account_id': 'self', 'include_ou_ids': [org.prod], 'exclude_ou_ids': [],
            'exclude_account_ids': [], 'include_management_account': False, 'default_regions': ['us-east-1'],
            'default_allowed_groups': ['team-a']}
    body.update(overrides)
    return body


# -- helpers for the organization sync --------------------------------------------------------------------------------

@pytest.fixture
def member_writes(monkeypatch):
    """Every write to an ACCOUNT item, as (operation, account id), from the moment the fixture is requested."""
    from botocore.client import BaseClient
    seen = []
    original = BaseClient._make_api_call

    def spy(self, operation_name, api_params):
        if operation_name in ('PutItem', 'UpdateItem', 'DeleteItem') and 'TableName' in api_params:
            key = api_params.get('Key') or api_params.get('Item') or {}
            sk = key.get('sk') or ''
            sk = sk.get('S', '') if isinstance(sk, dict) else sk       # the resource layer passes plain values
            if sk.startswith('ACCOUNT#'):
                seen.append((operation_name, sk[len('ACCOUNT#'):]))
        return original(self, operation_name, api_params)

    monkeypatch.setattr(BaseClient, '_make_api_call', spy)
    return seen
