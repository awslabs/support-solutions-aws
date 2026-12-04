# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The registered tool set and the rule that tools reach AWS only through the client factory."""

import re
from pathlib import Path

import pytest

import tools

EXPECTED = [
    'get_quota_details', 'scan_live_quotas', 'get_quota_history', 'analyze_usage_trend', 'predict_exhaustion',
    'correlate_events', 'analyze_throttle_events', 'quota_health_summary', 'multi_region_rollup',
    'estimate_cost_impact', 'what_if_simulation', 'request_quota_increase', 'list_accounts', 'compare_accounts',
    'fleet_overview', 'list_workloads', 'workload_overview',
]
TOOLS_DIR = Path(tools.__file__).parent
REMOVED = {'query_quotas', 'list_monitored_services'}


def specs():
    return {t.tool_name: t.tool_spec for t in tools.core_tools()}


def test_core_tools_are_the_seventeen_tools_in_order():
    assert [t.tool_name for t in tools.core_tools()] == EXPECTED


def test_inventory_tools_are_gone():
    assert not REMOVED & set(specs())
    assert not (TOOLS_DIR / 'query_quotas.py').exists()


@pytest.mark.parametrize('name', [n for n in EXPECTED if n not in ('request_quota_increase', 'list_accounts',
                                                                   'compare_accounts', 'fleet_overview', 'list_workloads',
                                                                   'workload_overview')])
def test_every_aws_tool_takes_account_id_and_region(name):
    properties = specs()[name]['inputSchema']['json']['properties']
    assert 'account_id' in properties and (name == 'multi_region_rollup' or 'region' in properties)
    assert properties['account_id']['type'] == 'string'


def test_multi_account_tools_take_lists():
    props = specs()['compare_accounts']['inputSchema']['json']['properties']
    assert {'service_code', 'quota_code', 'account_ids', 'regions'} == set(props)
    fleet = specs()['fleet_overview']['inputSchema']['json']['properties']
    assert {'service_codes', 'account_ids', 'min_utilization', 'top_n', 'regions'} == set(fleet)
    assert set(specs()['list_accounts']['inputSchema']['json']['properties']) == {
        'q', 'organization', 'ou', 'status', 'limit', 'next_token'}


def test_tool_descriptions_are_short_and_every_parameter_is_documented():
    for name, spec in specs().items():
        if name == 'request_quota_increase':
            continue
        assert len(spec['description']) < 700, name
        for param, schema in spec['inputSchema']['json']['properties'].items():
            assert schema.get('description'), f'{name}.{param}'


def test_no_tool_or_helper_creates_boto3_clients_directly():
    offenders = []
    for path in sorted(TOOLS_DIR.glob('*.py')):
        if path.name == 'request_increase.py':
            continue
        if re.search(r'boto3\.(client|resource|session)|import boto3|from boto3', path.read_text()):
            offenders.append(path.name)
    assert offenders == []
