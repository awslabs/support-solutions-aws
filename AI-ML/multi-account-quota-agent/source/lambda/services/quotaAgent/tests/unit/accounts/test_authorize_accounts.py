# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""api.common.authorize_accounts: the wrapper that callers with their own list of accounts still use."""

import pytest

from api import common, deps
from api.http import ApiError
from .conftest import MEMBER, OTHER_ID, OUTSIDER, SPOKE_ID, register

REFUSAL = (404, 'account_not_found', 'One or more selected accounts are not available to you')


@pytest.fixture(autouse=True)
def the_registry_of_the_test(registry, monkeypatch):
    monkeypatch.setattr(deps, 'account_registry', lambda: registry)


def refusal_of(ctx, accounts):
    with pytest.raises(ApiError) as caught:
        common.authorize_accounts(ctx, accounts)
    return caught.value.status, caught.value.error, caught.value.message


def test_accounts_the_caller_may_use_pass_and_so_does_an_empty_list(registry):
    register(registry, SPOKE_ID, allowed_groups=['team-a'])

    assert common.authorize_accounts(MEMBER, [SPOKE_ID]) is None
    assert common.authorize_accounts(MEMBER, []) is None


def test_one_account_the_caller_may_not_use_refuses_the_whole_list(registry):
    register(registry, SPOKE_ID, allowed_groups=['team-a'])
    register(registry, OTHER_ID, alias='Other', allowed_groups=['team-b'])

    assert refusal_of(MEMBER, [SPOKE_ID, OTHER_ID]) == REFUSAL


def test_an_unknown_account_and_one_the_caller_may_not_use_are_refused_in_the_same_words(registry):
    register(registry, SPOKE_ID, allowed_groups=['team-a'])

    assert refusal_of(MEMBER, ['999999999999']) == REFUSAL == refusal_of(OUTSIDER, [SPOKE_ID])


def test_a_selector_that_cannot_be_read_is_a_bad_request():
    status, error, _ = refusal_of(MEMBER, ['not an account'])

    assert (status, error) == (400, 'invalid_request')
