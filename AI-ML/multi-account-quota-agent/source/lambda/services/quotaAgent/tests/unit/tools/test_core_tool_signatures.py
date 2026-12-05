# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Every AWS-calling core tool can be pointed at an account and a region."""

import pytest

from tools import core_tools

SINGLE_TARGET = {'account_id', 'region'}
FAN_OUT = {
    'multi_region_rollup': {'account_id', 'regions'},     # one account, several Regions
    'compare_accounts': {'account_ids', 'regions'},       # several accounts
    'fleet_overview': {'account_ids', 'regions'},         # selectors; the Regions default to each account's own
}
NO_AWS_TARGET = {'list_accounts', 'list_workloads', 'workload_overview'}


def properties(tool):
    return set(tool.tool_spec['inputSchema']['json']['properties'])


@pytest.mark.parametrize('tool', core_tools(), ids=lambda t: t.tool_name)
def test_tool_takes_an_account_and_a_region(tool):
    if tool.tool_name in NO_AWS_TARGET:
        return
    expected = FAN_OUT.get(tool.tool_name, SINGLE_TARGET)
    assert expected <= properties(tool), f'{tool.tool_name} is missing {expected - properties(tool)}'


def test_tool_names_are_unique():
    names = [t.tool_name for t in core_tools()]
    assert len(names) == len(set(names))


def test_no_tool_still_takes_an_approval_token():
    assert not [t.tool_name for t in core_tools() if 'approval_token' in properties(t)]
