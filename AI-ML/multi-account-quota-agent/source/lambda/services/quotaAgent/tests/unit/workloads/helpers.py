# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Shared builders for the workloads tests: request contexts, account views, a manual clock, a moto state table."""

from typing import Iterable, Optional, Tuple

from accounts.models import STATUS_ACTIVE, AccountView, SOURCE_ORG
from context import Actor, RequestContext

HUB_REAL_ID = '111122223333'
ACCOUNT_A = '210987654321'
ACCOUNT_B = '555566667777'
ACCOUNT_C = '444455556666'
ORG = 'o-abcde12345'
OU_PROD = 'ou-ab12-11111111'
OU_DEV = 'ou-ab12-22222222'


def ctx_for(sub: str = 'sub-bob', groups: Iterable[str] = (), correlation_id: str = 'corr-0001-abcd') -> RequestContext:
    actor = Actor(sub=sub, username=sub, email=f'{sub}@example.test', groups=tuple(groups), source_ip='203.0.113.9',
                  user_agent_hash='')
    return RequestContext(correlation_id=correlation_id, request_id='req-1', actor=actor, method='GET', path='/workloads',
                          session_id='session-0001', started_at=0.0, account_id='', region='us-east-1')


def approver_ctx(sub: str = 'sub-alice') -> RequestContext:
    return ctx_for(sub, ('quota-approvers',))


def account(account_id: str, alias: str, *, groups: Tuple[str, ...] = (), status: str = STATUS_ACTIVE,
            regions: Tuple[str, ...] = ('us-east-1',), org: Optional[str] = None, ou_path: Tuple[str, ...] = ()
            ) -> AccountView:
    """A registered (spoke) account; with `org` it is an imported member of that organization."""
    extra = {'source': SOURCE_ORG, 'org_id': org, 'ou_id': ou_path[-1] if ou_path else '', 'ou_path': ou_path} if org else {}
    return AccountView(account_id=account_id, alias=alias, role_arn=f'arn:aws:iam::{account_id}:role/MultiAccountQuotaAgentSpokeRole',
                       regions=regions, allowed_groups=groups, status=status, **extra)


class Clock:
    """A settable time.time replacement."""

    def __init__(self, now: float = 1_760_000_000.0):
        self.now = now

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds
