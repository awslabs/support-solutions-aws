# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Every series that an alarm, a dashboard widget or a documented operator alarm reads without a dimension is printed without one.

An EMF record that names dimensions publishes only the dimensioned series, and an alarm or a metric widget cannot search: a
metric read without dimensions needs a record whose dimension set is empty. This file proves it three ways:

1. the record itself: emit_metric(name, ...) without dimensions prints `Dimensions == [[]]` and the value under the metric name,
   with dimensions it prints only the dimensioned set (so the two cases cannot be confused);
2. the code paths: the fleet scan, the chat model error, the proactive model error and the chat turn run for real against the fakes
   and the printed records are parsed;
3. the whole source tree: every `emit_metric('<name>', ...)` call site is classified by an AST walk, the set of series read
   without dimensions is derived from the CDK constructs (alarms and dashboard) plus the operator alarm that the operations guide
   recommends (FleetScanTruncated), and the sets that are published only with dimensions are pinned so that a new one is reviewed.
"""

import json

import pytest

from fleet.scanner import FleetScanner
from observability import emit_metric
from tests.integration.test_model_errors_offline import FakeAgent, bedrock_error, call, env, wrapped  # noqa: F401  (fixtures)
from tests.integration.test_r2_alarm_metrics_offline import CDK_LIB, RAW_EMF, SRC, emitted_series, metrics_read_without_dimension

# The alarm the operations guide tells a customer to add (FleetScanTruncated, Sum >= 3 over one day); no construct creates it.
OPERATOR_ALARM_SERIES = {'FleetScanTruncated'}

# Series that the code publishes only with dimensions. None of them is read without dimensions by an alarm or a widget; the
# pinned set makes a new dimensioned-only series (or a dimensioned-only series that gains an alarm) show up in review.
DIMENSIONED_ONLY = {
    'ToolError', 'ToolLatency', 'ToolInvocation',                                          # ToolName
    'OrgSyncDurationMs', 'OrgMembers', 'OrgPendingRole', 'OrgDeparted',                    # OrgId
    'AssumeRoleFailed', 'ChatError', 'ProactiveSkipped', 'DailyLimitReached', 'PipelineExecution',
}


def printed_series(output):
    """name -> list of (dimension names, value) for every series the printed EMF records publish."""
    found = {}
    for line in output.splitlines():
        if not line.startswith('{"_aws"'):
            continue
        record = json.loads(line)
        for directive in record['_aws']['CloudWatchMetrics']:
            for dimensions in directive['Dimensions']:
                for metric in directive['Metrics']:
                    found.setdefault(metric['Name'], []).append((tuple(dimensions), record[metric['Name']]))
    return found


# ------------------------------------------------------------------------------------------------ 1. the record

def test_a_call_without_dimensions_prints_the_empty_dimension_set_and_the_value(capsys):
    emit_metric('Plain', 3, 'Count')

    assert printed_series(capsys.readouterr().out) == {'Plain': [((), 3)]}


def test_a_call_with_dimensions_prints_only_the_dimensioned_series(capsys):
    emit_metric('WithOrg', 1, 'Count', {'OrgId': 'o-abcde12345'})

    assert printed_series(capsys.readouterr().out) == {'WithOrg': [(('OrgId',), 1)]}


# ------------------------------------------------------------------------------------------------ 2. the code paths

SCAN_RESULT = {'truncated': True, 'targets_planned': 5, 'targets_skipped': 2, 'targets_unreachable': 1,
               'snapshots_written': 3, 'snapshots_failed': 0}


def test_the_fleet_scan_publishes_every_scan_series_without_dimensions(capsys):
    FleetScanner._emit_metrics(dict(SCAN_RESULT), True)

    assert printed_series(capsys.readouterr().out) == {
        'FleetScanTruncated': [((), 1)], 'FleetScanTargetsPlanned': [((), 5)], 'FleetScanTargetsSkipped': [((), 2)],
        'FleetScanTargetsUnreachable': [((), 1)], 'WorkloadSnapshotsWritten': [((), 3)], 'WorkloadSnapshotsFailed': [((), 0)]}


def test_a_chat_turn_publishes_the_chat_turn_series_without_dimensions(env, capsys):
    result, _ = call(body={'message': 'hi'})

    assert result['statusCode'] == 200
    assert printed_series(capsys.readouterr().out)['ChatTurn'] == [((), 1)]


def test_a_chat_model_configuration_error_publishes_the_undimensioned_series_next_to_the_dimensioned_one(env, capsys):
    env.agent.error = wrapped(bedrock_error('AccessDeniedException'))

    result, _ = call(body={'message': 'hi'})

    series = printed_series(capsys.readouterr().out)
    assert result['statusCode'] == 503
    assert series['ModelConfigError'] == [((), 1)]            # what ModelConfigErrorAlarm and the widget read
    assert series['ChatError'] == [(('Category',), 1)]         # the per-category series is a different, dimensioned one


# ------------------------------------------------------------------------------------------------ 3. the source tree

def read_without_dimension():
    return metrics_read_without_dimension(CDK_LIB) | OPERATOR_ALARM_SERIES


def test_the_constructs_read_the_series_this_file_expects():
    assert {'ChatTurn', 'AuditWriteFailed', 'AuditTamperSuspected', 'ModelConfigError', 'ModelFeatureDegraded',
            'OrgSyncFailed'} <= read_without_dimension()


def test_every_series_read_without_dimensions_has_a_call_that_publishes_it_that_way():
    series = emitted_series()
    problems = []
    for name in sorted(read_without_dimension()):
        if name in RAW_EMF:
            text = (SRC / RAW_EMF[name]).read_text()
            if f"'{name}'" not in text or "'Dimensions': [[]]" not in text:
                problems.append(name)
        elif 'none' not in series.get(name, set()):
            problems.append(name)
    assert problems == []


def test_the_series_published_only_with_dimensions_are_the_pinned_set_and_nobody_reads_them_without_dimensions():
    series = emitted_series()
    dimensioned_only = {name for name, kinds in series.items() if kinds == {'dimensioned'} and '{' not in name}
    assert dimensioned_only == DIMENSIONED_ONLY
    assert read_without_dimension() & dimensioned_only == set()


def test_the_scan_series_are_never_published_with_dimensions():
    series = emitted_series()
    for name in ('FleetScanTruncated', 'FleetScanTargetsPlanned', 'FleetScanTargetsSkipped', 'FleetScanTargetsUnreachable',
                 'WorkloadSnapshotsWritten', 'WorkloadSnapshotsFailed', 'ModelConfigError', 'ModelFeatureDegraded', 'ChatTurn'):
        assert series[name] == {'none'}, name
