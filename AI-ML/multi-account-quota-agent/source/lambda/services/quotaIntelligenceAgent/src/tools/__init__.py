# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Agent tools. All AWS access goes through accounts.factory.get_client_factory()."""

from typing import Callable, List

from . import (
    analyze_trend, compare_accounts, correlate_events, cost_impact, fleet_overview, health_summary,
    list_accounts, live_quota_scanner, multi_region_rollup, predict_exhaustion, quota_details, request_increase,
    throttle_events, what_if, workloads,
)


def core_tools() -> List[Callable]:
    """The built-in tools, in the order the model sees them."""
    return [
        quota_details.get_quota_details,
        live_quota_scanner.scan_live_quotas,
        live_quota_scanner.get_quota_history,
        analyze_trend.analyze_usage_trend,
        predict_exhaustion.predict_exhaustion,
        correlate_events.correlate_events,
        throttle_events.analyze_throttle_events,
        health_summary.quota_health_summary,
        multi_region_rollup.multi_region_rollup,
        cost_impact.estimate_cost_impact,
        what_if.what_if_simulation,
        request_increase.request_quota_increase,
        list_accounts.list_accounts,
        compare_accounts.compare_accounts,
        fleet_overview.fleet_overview,
        # Appended last on purpose: a test slices the tool names the model sees by len(core_tools()).
        workloads.list_workloads,
        workloads.workload_overview,
    ]
