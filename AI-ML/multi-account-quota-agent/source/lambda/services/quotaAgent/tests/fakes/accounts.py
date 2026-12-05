# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Fake account registry with the surface of the account registry and the exception names the handler maps."""

from dataclasses import dataclass, field
from typing import List, Optional


class AccountNotFound(Exception):
    pass


class AccountForbidden(Exception):
    pass


class AccountAccessError(Exception):
    def __init__(self, account_id: str, reason: str):
        super().__init__(reason)
        self.account_id = account_id
        self.reason = reason


@dataclass
class AccountView:
    account_id: str
    alias: str
    role_arn: str = ''
    regions: List[str] = field(default_factory=lambda: ['us-east-1'])
    status: str = 'active'
    last_verified_at: Optional[str] = None


@dataclass
class RegistrationResult:
    account: AccountView
    created: bool
    external_id: str
    spoke_template_url: str
    deploy_command: str


@dataclass
class VerifyResult:
    account_id: str
    ok: bool
    status: str
    error: str = ''


class FakeAccountRegistry:
    def __init__(self, accounts: Optional[List[AccountView]] = None, verify_ok: bool = True):
        self.accounts = accounts or [AccountView('self', 'This account')]
        self.verify_ok = verify_ok
        self.registered: List[dict] = []
        self.removed: List[str] = []

    def list_accessible(self, ctx):
        return list(self.accounts)

    def register(self, ctx, account_id, *, alias, regions=None, allowed_groups=None, role_arn=None,
                 external_id=None):
        if account_id == '000000000000':
            raise ValueError('account already registered')
        self.registered.append({'account_id': account_id, 'alias': alias, 'regions': regions,
                                'allowed_groups': allowed_groups, 'role_arn': role_arn,
                                'external_id': external_id})
        view = AccountView(account_id, alias, role_arn or f'arn:aws:iam::{account_id}:role/MultiAccountQuotaAgentSpokeRole',
                           regions=regions or ['us-east-1'], status='pending')
        return RegistrationResult(view, True, external_id or 'EXTERNAL-ID-SECRET', 'https://example.test/spoke.yaml',
                                  f'aws cloudformation deploy --stack-name qs-spoke ({account_id})')

    def verify(self, ctx, account_id):
        if account_id == '999999999999':
            raise AccountNotFound(account_id)
        if account_id == '888888888888':
            raise AccountAccessError(account_id, 'role not assumable')
        return VerifyResult(account_id, self.verify_ok, 'active' if self.verify_ok else 'error', '' if self.verify_ok else 'denied')

    def remove(self, ctx, account_id):
        if account_id == '999999999999':
            return False
        self.removed.append(account_id)
        return True

    # -- the listing surface of the real registry, over the same pure functions ------------------

    def _real_views(self, ctx):
        from accounts.models import AccountView as RealView
        return [RealView(account_id=v.account_id, alias=v.alias, role_arn=v.role_arn, regions=tuple(v.regions), status=v.status,
                         last_verified_at=v.last_verified_at or '') for v in self.list_accessible(ctx)]

    def list_page(self, ctx, **kwargs):
        from accounts.registry import page_views
        return page_views(self._real_views(ctx), **kwargs)

    def accounts_summary(self, ctx):
        from accounts.registry import build_accounts_summary
        return build_accounts_summary(self._real_views(ctx), {})

    def directory_summary(self, ctx, *, label_limit=20):
        from accounts.registry import build_directory_summary
        return build_directory_summary(self._real_views(ctx), {}, label_limit)

    def resolve_selectors(self, ctx, selectors, **kwargs):
        from accounts import selection
        return selection.resolve(self, ctx, selectors, **kwargs)


class StaticRegistry:
    """An account registry over real AccountView objects, for tests of code that reads the listing.

    `views` may be a list or a callable returning one (so a test can change the fleet while the code runs). It serves
    list_accessible, list_page, the summaries and resolve_selectors with the same pure functions as the real registry;
    `listings` counts list_accessible calls."""

    def __init__(self, views, directory=None):
        self._views = views
        self.directory = directory or {}
        self.listings = 0

    def list_accessible(self, ctx):
        self.listings += 1
        return list(self._views() if callable(self._views) else self._views)

    def list_page(self, ctx, **kwargs):
        from accounts.registry import page_views
        return page_views(self.list_accessible(ctx), **kwargs)

    def accounts_summary(self, ctx):
        from accounts.registry import build_accounts_summary
        return build_accounts_summary(self.list_accessible(ctx), self.directory)

    def directory_summary(self, ctx, *, label_limit=20):
        from accounts.registry import build_directory_summary
        return build_directory_summary(self.list_accessible(ctx), self.directory, label_limit)

    def resolve_selectors(self, ctx, selectors, **kwargs):
        from accounts import selection
        return selection.resolve(self, ctx, selectors, **kwargs)
