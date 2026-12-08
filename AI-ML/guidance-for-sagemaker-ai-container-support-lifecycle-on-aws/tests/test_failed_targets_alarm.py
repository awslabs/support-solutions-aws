# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""A target that cannot be scanned must raise an alarm in both stacks, and the alarm must watch the real metric."""
import json
from datetime import datetime, timezone

import pytest
from cfn_loader import load_template

from src.collector.config import Settings
from src.collector.metrics import emit_metrics

TEMPLATES = ["template.yaml", "template-organization.yaml"]
ALERT_ACTION = {"Fn::If": ["SelfProvisionTopic", {"Ref": "AlertTopic"}, {"Ref": "AlarmNotificationTopicArn"}]}


@pytest.fixture(scope="module", params=TEMPLATES)
def alarm(request):
    return load_template(request.param)["Resources"]["FailedTargetsAlarm"]["Properties"]


def test_the_alarm_rings_when_any_target_failed_and_is_quiet_without_data(alarm):
    assert alarm["MetricName"] == "FailedTargets"
    assert alarm["Statistic"] == "Maximum"
    assert alarm["Threshold"] == 0 and alarm["ComparisonOperator"] == "GreaterThanThreshold"
    assert alarm["EvaluationPeriods"] == 1
    assert alarm["TreatMissingData"] == "notBreaching"


def test_the_alarm_clears_within_hours_so_the_next_failing_run_rings_again(alarm):
    assert alarm["Period"] <= 3600


def test_the_alarm_tells_the_same_topic_as_the_other_alarms(alarm):
    assert alarm["AlarmActions"] == [ALERT_ACTION]


def test_the_alarm_has_no_dimensions_because_the_metric_has_none(alarm):
    assert "Dimensions" not in alarm


def _settings(strategy):
    return Settings.from_env({"METRIC_STRATEGY": strategy, "ALERT_LEAD_DAYS": "90"})


class _Cloudwatch:
    def __init__(self):
        self.data = []

    def put_metric_data(self, Namespace, MetricData):  # noqa: N803 - the SDK's parameter names
        self.data.extend((Namespace, item) for item in MetricData)


@pytest.mark.parametrize("strategy", ["emf", "aggregate", "per-endpoint"])
def test_every_metric_strategy_publishes_the_metric_the_alarm_watches(alarm, strategy):
    when = datetime(2026, 11, 24, tzinfo=timezone.utc)
    lines, client = [], _Cloudwatch()
    emit_metrics([], _settings(strategy), run_time=when, failed_targets=2, cloudwatch=client, emf_sink=lines.append)
    if strategy == "emf":
        directive = json.loads(lines[-1])
        assert directive["_aws"]["CloudWatchMetrics"][0]["Namespace"] == alarm["Namespace"]
        assert directive["_aws"]["CloudWatchMetrics"][0]["Dimensions"] == [[]]
        assert directive["FailedTargets"] == 2
        assert {"Name": alarm["MetricName"], "Unit": "Count"} in directive["_aws"]["CloudWatchMetrics"][0]["Metrics"]
    else:
        published = [(ns, item) for ns, item in client.data if item["MetricName"] == alarm["MetricName"]]
        assert published and published[0][0] == alarm["Namespace"]
        assert published[0][1]["Value"] == 2 and "Dimensions" not in published[0][1]
