# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Contract tests for the organization-wide state machine definition.

The definition is Amazon States Language embedded in the template, so the unit
tests cannot exercise it. These tests pin the properties the Lambda code relies
on, and the ones that fail a deploy or a run if they drift.
"""

import copy
import json
from pathlib import Path

import cfnlint
import jsonschema
import pytest
from cfn_loader import load_template


@pytest.fixture(scope="module")
def template():
    return load_template("template-organization.yaml")


@pytest.fixture(scope="module")
def definition(template):
    return template["Resources"]["ScanStateMachine"]["Properties"]["Definition"]


@pytest.fixture(scope="module")
def scan_all(definition):
    return definition["States"]["ScanAll"]


TRANSIENT = {
    "Lambda.ServiceException",
    "Lambda.AWSLambdaException",
    "Lambda.SdkClientException",
    "Lambda.TooManyRequestsException",
}


def _errors(retry):
    return {e for rule in retry for e in rule["ErrorEquals"]}


def test_limits_are_read_as_numbers_not_substituted_text(template, scan_all):
    # DefinitionSubstitutions only produces strings, and the Map state needs numbers.
    subs = template["Resources"]["ScanStateMachine"]["Properties"]["DefinitionSubstitutions"]
    assert set(subs) == {"DiscoveryArn", "WorkerArn", "AggregatorArn"}
    assert "MaxConcurrency" not in scan_all
    assert "ToleratedFailurePercentage" not in scan_all
    assert scan_all["MaxConcurrencyPath"] == "$.max_concurrency"
    assert scan_all["ToleratedFailurePercentagePath"] == "$.tolerated_failure_percentage"


def test_map_paths_match_what_discovery_returns(definition, scan_all):
    selector = definition["States"]["Discover"]["ResultSelector"]
    for path in (scan_all["MaxConcurrencyPath"], scan_all["ToleratedFailurePercentagePath"]):
        assert f"{path.removeprefix('$.')}.$" in selector


def test_discovery_receives_the_limits_from_the_stack_parameters(template):
    env = template["Resources"]["DiscoveryFunction"]["Properties"]["Environment"]["Variables"]
    assert env["FANOUT_MAX_CONCURRENCY"] == {"Ref": "MaxConcurrency"}
    assert env["FANOUT_TOLERATED_FAILURE_PERCENTAGE"] == {"Ref": "ToleratedFailurePercentage"}


def test_parameter_bounds(template):
    params = template["Parameters"]
    assert params["MaxConcurrency"]["MinValue"] >= 1
    assert params["ToleratedFailurePercentage"]["MinValue"] == 0
    assert params["ToleratedFailurePercentage"]["MaxValue"] == 100
    assert 0 <= params["ToleratedFailurePercentage"]["Default"] <= 100


def test_worker_reserves_the_map_concurrency(template):
    worker = template["Resources"]["WorkerFunction"]["Properties"]
    assert worker["ReservedConcurrentExecutions"] == {"Ref": "MaxConcurrency"}


def test_worker_task_retries_and_trims_its_output(scan_all):
    task = scan_all["ItemProcessor"]["States"]["ScanTarget"]
    errors = _errors(task["Retry"])
    assert TRANSIENT <= errors
    assert "States.TaskFailed" in errors
    # The task's full Lambda response would overflow the Map output at scale.
    assert task["ResultSelector"] == {"ok.$": "$.Payload.ok"}
    # States.ALL must be the last rule if present; none of ours should shadow a later rule.
    names = [rule["ErrorEquals"] for rule in task["Retry"]]
    assert ["States.ALL"] not in names[:-1]


def test_discover_and_aggregate_retry_only_transient_errors(definition):
    for name in ("Discover", "Aggregate"):
        errors = _errors(definition["States"][name]["Retry"])
        assert errors == TRANSIENT, name
    # Retrying a handler failure in the aggregator could send an alert twice.
    assert "States.TaskFailed" not in _errors(definition["States"]["Aggregate"]["Retry"])


def test_aggregate_receives_the_target_list_for_failure_accounting(definition):
    payload = definition["States"]["Aggregate"]["Parameters"]["Payload"]
    assert payload["targets_key.$"] == "$.targets_key"
    assert definition["States"]["Discover"]["ResultSelector"]["targets_key.$"] == "$.Payload.targets_key"


def _topic_ref(template):
    """The expression every alarm must use as its notification target."""
    return template["Resources"]["DlqDepthAlarm"]["Properties"]["AlarmActions"][0]


def test_failed_run_alarm_watches_this_state_machine_and_notifies(template):
    alarm = template["Resources"]["RunFailedAlarm"]["Properties"]
    assert alarm["Namespace"] == "AWS/States"
    assert alarm["MetricName"] == "ExecutionsFailed"
    assert alarm["Dimensions"] == [{"Name": "StateMachineArn", "Value": {"Ref": "ScanStateMachine"}}]
    assert alarm["Threshold"] == 0
    assert alarm["ComparisonOperator"] == "GreaterThanThreshold"
    # Days with no failures emit no datapoint, which must not read as an alarm.
    assert alarm["TreatMissingData"] == "notBreaching"
    assert alarm["AlarmActions"] == [_topic_ref(template)]


# cfn-lint does not validate a state machine that is defined inline in a SAM template, so these
# tests apply the Amazon States Language schema that ships with cfn-lint directly.
ASL_SCHEMA = (
    Path(cfnlint.__file__).parent / "data" / "schemas" / "other" / "step_functions" / "statemachine.json"
)


def _asl_errors(definition):
    schema = json.loads(ASL_SCHEMA.read_text())
    return list(jsonschema.validators.validator_for(schema)(schema).iter_errors(definition))


def _missing_targets(machine):
    """Names that StartAt or Next point to but that no state defines, at every nesting level."""
    states = machine["States"]
    targets = [machine["StartAt"]] + [t for state in states.values() for t in (state.get("Next"),) if t]
    missing = [t for t in targets if t not in states]
    for state in states.values():
        nested = state.get("ItemProcessor")
        if nested:
            missing += _missing_targets(nested)
    return missing


def test_the_state_machine_definition_is_valid_amazon_states_language(definition):
    assert [e.message for e in _asl_errors(definition)] == []


def test_every_state_reference_points_to_a_defined_state(definition):
    assert _missing_targets(definition) == []


class TestTheChecksAboveCanFail:
    """A validator that accepts everything proves nothing, so show each check rejecting bad input."""

    def test_the_schema_rejects_a_limit_rendered_as_text(self, definition):
        # This is how the template once rendered MaxConcurrency, through text substitution.
        bad = copy.deepcopy(definition)
        scan = bad["States"]["ScanAll"]
        del scan["MaxConcurrencyPath"]
        scan["MaxConcurrency"] = "40"
        assert _asl_errors(bad)

    def test_the_schema_rejects_an_unknown_field(self, definition):
        bad = copy.deepcopy(definition)
        bad["States"]["ScanAll"]["NotARealField"] = True
        assert _asl_errors(bad)

    def test_the_reference_check_finds_a_state_that_does_not_exist(self, definition):
        bad = copy.deepcopy(definition)
        bad["States"]["Discover"]["Next"] = "Nowhere"
        nested = copy.deepcopy(definition)
        nested["States"]["ScanAll"]["ItemProcessor"]["StartAt"] = "Missing"
        assert _missing_targets(bad) == ["Nowhere"]
        assert _missing_targets(nested) == ["Missing"]
