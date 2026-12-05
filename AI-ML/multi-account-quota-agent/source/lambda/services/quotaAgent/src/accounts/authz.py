# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Who may see and use which account.

Approvers (group quota-approvers) use every registered account. Everyone else uses the
hub account plus the accounts whose allowed_groups intersect their groups. The fleet
scanner is a trusted system caller that reads every registered account; it never writes.
"""

import os
from typing import Any, Optional, Tuple

from accounts.models import AccountView

DEFAULT_APPROVER_GROUP = 'quota-approvers'
FLEET_SCAN_SUB = 'system:fleet-scan'


def current_context() -> Optional[Any]:
    """The RequestContext of the running request, or None outside a request (scripts, unit tests)."""
    from context import get_current_context
    return get_current_context()


def approver_group() -> str:
    return os.environ.get('INCREASE_APPROVER_GROUP') or DEFAULT_APPROVER_GROUP


def actor_sub(ctx: Optional[Any]) -> str:
    return getattr(getattr(ctx, 'actor', None), 'sub', '') or ''


def actor_groups(ctx: Optional[Any]) -> Tuple[str, ...]:
    return tuple(getattr(getattr(ctx, 'actor', None), 'groups', ()) or ())


def is_approver(ctx: Optional[Any]) -> bool:
    return approver_group() in actor_groups(ctx)


def is_fleet_scanner(ctx: Optional[Any]) -> bool:
    return actor_sub(ctx) == FLEET_SCAN_SUB


def can_use(ctx: Optional[Any], view: AccountView) -> bool:
    if view.is_hub or is_approver(ctx) or is_fleet_scanner(ctx):
        return True
    return bool(set(view.allowed_groups) & set(actor_groups(ctx)))
