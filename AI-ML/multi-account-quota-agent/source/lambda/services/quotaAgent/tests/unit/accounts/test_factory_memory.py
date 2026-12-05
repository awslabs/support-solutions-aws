# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Client memory: one shared Session, at most MAX_CLIENTS_PER_ENTRY clients per credentials entry.

Neither test is a timing test: the first counts Session constructions, the second bounds the memory of 300 clients.
"""

import threading
import tracemalloc

import boto3
import pytest

import accounts.factory as factory_module
from accounts.factory import MAX_CLIENTS_PER_ENTRY, ClientFactory
from accounts.models import AccountView
from accounts.org_sync import OrgSyncer, _Totals
from tests.fakes.audit import FakeAuditWriter
from .conftest import APPROVER, SSM_PREFIX, FakeSts, make_ctx, member_item

SERVICES = ('cloudwatch', 'service-quotas', 'ec2', 'logs', 'cloudtrail', 'dynamodb', 'sqs', 'lambda')


@pytest.fixture(autouse=True)
def fresh_session(monkeypatch):
    """Every test starts with no shared Session, so the number of constructions is the number it needed."""
    monkeypatch.setattr(factory_module, '_SESSION', None)


@pytest.fixture
def session_constructions(monkeypatch):
    seen = []
    original = boto3.session.Session.__init__

    def counting(self, *args, **kwargs):
        seen.append(threading.current_thread().name)
        original(self, *args, **kwargs)

    monkeypatch.setattr(boto3.session.Session, '__init__', counting)
    return seen


def spoke(n):
    return AccountView(account_id=f'{940000000000 + n}', alias=f'a{n}', role_arn=f'arn:aws:iam::{940000000000 + n}:role/R',
                       regions=('us-east-1', 'eu-west-1'), external_id_param=f'{SSM_PREFIX}/accounts/x/external-id')


class TestSharedSession:
    def test_all_clients_come_from_one_session(self, registry, clock, session_constructions, aws):
        aws.ssm.put_parameter(Name=f'{SSM_PREFIX}/accounts/x/external-id', Value='abcdefghijklmnop', Type='SecureString')
        factory = ClientFactory(registry=registry, sts_client=FakeSts(clock), clock=clock, audit=lambda *a: None)
        for n in range(5):
            for service in SERVICES[:3]:
                factory.client_for_account(spoke(n), service, 'us-east-1', ctx=APPROVER)
        factory.client('cloudwatch')                                          # a hub client
        assert len(session_constructions) == 1

    def test_the_default_sts_client_uses_the_shared_session_too(self, registry, session_constructions):
        sts = ClientFactory(registry=registry)._sts_client()
        assert sts.meta.service_model.service_name == 'sts' and len(session_constructions) == 1

    def test_clients_made_on_many_threads_still_come_from_one_session(self, registry, clock, session_constructions, aws):
        aws.ssm.put_parameter(Name=f'{SSM_PREFIX}/accounts/x/external-id', Value='abcdefghijklmnop', Type='SecureString')
        factory = ClientFactory(registry=registry, sts_client=FakeSts(clock), clock=clock, audit=lambda *a: None)
        barrier = threading.Barrier(16)
        errors = []

        def work(n):
            try:
                barrier.wait(timeout=10)
                factory.client_for_account(spoke(n), SERVICES[n % len(SERVICES)], 'us-east-1', ctx=APPROVER)
            except Exception as exc:  # noqa: BLE001 - collected for the assertion
                errors.append(exc)

        threads = [threading.Thread(target=work, args=(n,)) for n in range(16)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        assert errors == [] and len(session_constructions) == 1


class TestEntryBound:
    def test_an_entry_keeps_at_most_eight_clients_and_drops_the_oldest(self, registry, clock, aws):
        aws.ssm.put_parameter(Name=f'{SSM_PREFIX}/accounts/x/external-id', Value='abcdefghijklmnop', Type='SecureString')
        factory = ClientFactory(registry=registry, sts_client=FakeSts(clock), clock=clock, audit=lambda *a: None)
        view = spoke(0)
        first = factory.client_for_account(view, SERVICES[0], 'us-east-1', ctx=APPROVER)
        for service in SERVICES[1:]:
            factory.client_for_account(view, service, 'us-east-1', ctx=APPROVER)
        factory.client_for_account(view, 'sns', 'us-east-1', ctx=APPROVER)           # the ninth
        [entry] = list(factory._cache.values())
        assert MAX_CLIENTS_PER_ENTRY == 8 and len(entry.clients) == 8
        assert ('cloudwatch', 'us-east-1') not in entry.clients                       # the oldest went
        assert factory.client_for_account(view, SERVICES[0], 'us-east-1', ctx=APPROVER) is not first

    def test_using_a_client_again_keeps_it_among_the_newest(self, registry, clock, aws):
        aws.ssm.put_parameter(Name=f'{SSM_PREFIX}/accounts/x/external-id', Value='abcdefghijklmnop', Type='SecureString')
        factory = ClientFactory(registry=registry, sts_client=FakeSts(clock), clock=clock, audit=lambda *a: None)
        view = spoke(0)
        kept = factory.client_for_account(view, SERVICES[0], 'us-east-1', ctx=APPROVER)
        for service in SERVICES[1:]:
            factory.client_for_account(view, service, 'us-east-1', ctx=APPROVER)
            assert factory.client_for_account(view, SERVICES[0], 'us-east-1', ctx=APPROVER) is kept
        factory.client_for_account(view, 'sns', 'us-east-1', ctx=APPROVER)
        assert factory.client_for_account(view, SERVICES[0], 'us-east-1', ctx=APPROVER) is kept

    def test_client_cache_memory_is_bounded(self, registry, clock, aws):
        aws.ssm.put_parameter(Name=f'{SSM_PREFIX}/accounts/x/external-id', Value='abcdefghijklmnop', Type='SecureString')
        factory = ClientFactory(registry=registry, sts_client=FakeSts(clock), clock=clock, audit=lambda *a: None)
        for service in SERVICES:                                                 # the service models load once, outside the bound
            factory.client_for_account(spoke(999), service, 'us-east-1', ctx=APPROVER)
        tracemalloc.start()
        try:
            built = 0
            for n in range(40):
                for service in SERVICES:
                    factory.client_for_account(spoke(n), service, 'us-east-1', ctx=APPROVER)
                    built += 1
            current, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
        assert built == 320
        assert peak < 150 * 1024 * 1024, f'{peak / 1024 / 1024:.0f} MB for {built} clients'
        assert sum(len(e.clients) for e in factory._cache.values()) <= 128 * MAX_CLIENTS_PER_ENTRY


class TestVerifyPage:
    def test_verify_batch_does_not_create_a_session_per_client(self, orgs, org, registry, clock, aws, session_constructions):
        """A whole verify page of 200 members: two clients each (sts, service-quotas) on eight threads. The old factory made a
        Session for every one of them, about 3.4 GB."""
        param = f'{SSM_PREFIX}/accounts/{org.org_id}/external-id'
        aws.ssm.put_parameter(Name=param, Value='org-wide-id-0123456789', Type='SecureString')
        with aws.ddb.Table('qs-state').batch_writer() as batch:
            for n in range(200):
                batch.put_item(Item=member_item(f'{950000000000 + n}', f'm{n:03d}', org_id=org.org_id, status='pending_role',
                                                external_id_param=param))
        factory = ClientFactory(registry=registry, sts_client=FakeSts(clock), clock=clock, audit=lambda *a: None)
        syncer = OrgSyncer(orgs, factory=factory, clock=clock, audit=FakeAuditWriter())
        totals = _Totals()
        del session_constructions[:]
        syncer._verify_members(make_ctx('system:org-sync', ['quota-approvers']), org.org_id, 'sync-0001', totals,
                               lambda: 10 ** 9, manual=True)
        counts = totals.counts
        assert counts['verified_ok'] + counts['verified_failed'] == 200
        assert len(session_constructions) <= 1
