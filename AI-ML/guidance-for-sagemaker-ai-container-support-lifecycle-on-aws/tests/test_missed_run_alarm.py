# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""A run that never starts must raise an alarm in both stacks, and the alarm must watch the real metric."""
import json
from datetime import datetime, timezone

import pytest
from cfn_loader import load_template

from src.collector.config import Settings
from src.collector.metrics import emit_metrics

TEMPLATES = ["template.yaml", "template-organization.yaml"]
ALERT_ACTION = {"Fn::If": ["SelfProvisionTopic", {"Ref": "AlertTopic"}, {"Ref": "AlarmNotificationTopicArn"}]}


@pytest.fixture(scope="module", params=TEMPLATES)
def template(request):
    return load_template(request.param)


@pytest.fixture(scope="module")
def alarm(template):
    return template["Resources"]["MissedRunAlarm"]["Properties"]


def test_a_missing_metric_counts_as_a_breach_so_silence_rings(alarm):
    assert alarm["TreatMissingData"] == "breaching"
    assert alarm["Statistic"] == "SampleCount"
    assert alarm["ComparisonOperator"] == "LessThanThreshold" and alarm["Threshold"] == 1


def test_it_needs_every_day_in_the_window_to_be_empty_so_one_late_run_does_not_ring(alarm, template):
    assert alarm["Period"] == 86400
    assert alarm["EvaluationPeriods"] == {"Ref": "MissedRunAlarmDays"}
    assert alarm["DatapointsToAlarm"] == {"Ref": "MissedRunAlarmDays"}
    param = template["Parameters"]["MissedRunAlarmDays"]
    assert param["Default"] == 2 and param["MinValue"] == 1 and param["MaxValue"] == 7


def test_the_alarm_tells_the_same_topic_as_the_other_alarms(alarm):
    assert alarm["AlarmActions"] == [ALERT_ACTION]
    assert "Dimensions" not in alarm


def _settings(strategy):
    return Settings.from_env({"METRIC_STRATEGY": strategy, "ALERT_LEAD_DAYS": "90"})


class _Cloudwatch:
    def __init__(self):
        self.data = []

    def put_metric_data(self, Namespace, MetricData):  # noqa: N803 - the SDK's parameter names
        self.data.extend((Namespace, item) for item in MetricData)


@pytest.mark.parametrize("strategy", ["emf", "aggregate", "per-endpoint"])
def test_every_metric_strategy_publishes_the_metric_on_every_run_even_for_an_empty_fleet(alarm, strategy):
    when = datetime(2026, 11, 25, tzinfo=timezone.utc)
    lines, client = [], _Cloudwatch()
    emit_metrics([], _settings(strategy), run_time=when, failed_targets=0, cloudwatch=client, emf_sink=lines.append)
    if strategy == "emf":
        directive = json.loads(lines[-1])
        assert directive["FailedTargets"] == 0
        assert {"Name": alarm["MetricName"], "Unit": "Count"} in directive["_aws"]["CloudWatchMetrics"][0]["Metrics"]
        assert directive["_aws"]["CloudWatchMetrics"][0]["Namespace"] == alarm["Namespace"]
        assert directive["_aws"]["CloudWatchMetrics"][0]["Dimensions"] == [[]]
    else:
        published = [(ns, item) for ns, item in client.data if item["MetricName"] == alarm["MetricName"]]
        assert published and published[0][0] == alarm["Namespace"] and published[0][1]["Value"] == 0
