# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The upgrade guide's sample script must run against the SageMaker API's request shapes.

The script is documentation, so it can rot silently. These tests run it against a stubbed client, which
validates every request against the SDK's model, and check the promises the guide makes.
"""
import re
import runpy
import tempfile
from pathlib import Path

import boto3
import pytest
from botocore.stub import Stubber

GUIDE = Path(__file__).resolve().parent.parent / "docs" / "upgrade-guide.md"
ARN = "arn:aws:sagemaker:us-east-1:123456789012:"
# Placeholder credentials for stubbed clients. Passed as a mapping so a scanner does not mistake them for a secret.
FAKE_CREDENTIALS = {"aws_access_key_id": "x", "aws_secret_access_key": "x"}
NEW_IMAGE = "763104351884.dkr.ecr.us-east-1.amazonaws.com/pytorch:2.14.0-cu133-amzn2023-sagemaker"


@pytest.fixture(scope="module")
def guide():
    return GUIDE.read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def script(guide):
    return re.search(r"```python\n(.*?)```", guide, re.S).group(1)


def _execute(script):
    """Run the guide's script as a file, the way a reader would, and return its globals."""
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "upgrade_guide.py"
        path.write_text(script, encoding="utf-8")
        return runpy.run_path(str(path))


def _client():
    return boto3.client("sagemaker", region_name="us-east-1", **FAKE_CREDENTIALS)


def _endpoint(config_name):
    return {
        "EndpointName": "my-endpoint",
        "EndpointArn": ARN + "endpoint/my-endpoint",
        "EndpointConfigName": config_name,
        "EndpointStatus": "InService",
        "CreationTime": 0,
        "LastModifiedTime": 0,
    }


def _variant(name, model):
    return {"VariantName": name, "ModelName": model, "InitialInstanceCount": 2, "InstanceType": "ml.g5.xlarge", "InitialVariantWeight": 1.0}


def _model(name):
    return {
        "ModelName": name,
        "ModelArn": ARN + "model/" + name,
        "CreationTime": 0,
        "ExecutionRoleArn": "arn:aws:iam::123456789012:role/r",
        "PrimaryContainer": {"Image": "old", "ModelDataUrl": "s3://amzn-s3-demo-bucket/m.tar.gz", "Environment": {"A": "b"}},
    }


def _run(script, monkeypatch, config, models):
    client = _client()
    stub = Stubber(client)
    stub.add_response("describe_endpoint", _endpoint("cfg"))
    stub.add_response("describe_endpoint_config", config)
    for name in models:
        stub.add_response("describe_model", _model(name))
        stub.add_response("create_model", {"ModelArn": ARN + "model/new"})
    stub.add_response("create_endpoint_config", {"EndpointConfigArn": ARN + "endpoint-config/new"})
    stub.add_response("update_endpoint", {"EndpointArn": ARN + "endpoint/my-endpoint"})
    stub.add_response("describe_endpoint", _endpoint("new"))
    calls = []
    client.meta.events.register("provide-client-params.sagemaker.*", lambda params, model, **kw: calls.append((model.name, dict(params))))
    stub.activate()
    monkeypatch.setattr(boto3, "client", lambda *a, **k: client)
    _execute(script)
    stub.assert_no_pending_responses()
    return calls


def test_the_script_runs_and_swaps_the_image_on_every_variant_and_shadow_variant(script, monkeypatch):
    config = {
        "EndpointConfigName": "cfg",
        "EndpointConfigArn": ARN + "endpoint-config/cfg",
        "CreationTime": 0,
        "ProductionVariants": [_variant("AllTraffic", "m1")],
        "ShadowProductionVariants": [_variant("shadow", "m2")],
        "KmsKeyId": "alias/key",
    }
    calls = _run(script, monkeypatch, config, ["m1", "m2"])
    created = [params for name, params in calls if name == "CreateModel"]
    assert [p["PrimaryContainer"]["Image"] for p in created] == [NEW_IMAGE, NEW_IMAGE]
    new_config = next(p for name, p in calls if name == "CreateEndpointConfig")
    assert new_config["KmsKeyId"] == "alias/key"
    assert new_config["ProductionVariants"][0]["VariantName"] == "AllTraffic"
    assert new_config["ShadowProductionVariants"][0]["VariantName"] == "shadow"
    assert new_config["ProductionVariants"][0]["ModelName"].startswith("m1-")


def test_two_variants_that_share_a_model_share_one_new_model(script, monkeypatch):
    config = {
        "EndpointConfigName": "cfg",
        "EndpointConfigArn": ARN + "endpoint-config/cfg",
        "CreationTime": 0,
        "ProductionVariants": [_variant("a", "m1"), _variant("b", "m1")],
    }
    calls = _run(script, monkeypatch, config, ["m1"])
    assert [name for name, _ in calls].count("CreateModel") == 1


def test_the_update_rolls_back_on_an_alarm(script, monkeypatch):
    config = {
        "EndpointConfigName": "cfg",
        "EndpointConfigArn": ARN + "endpoint-config/cfg",
        "CreationTime": 0,
        "ProductionVariants": [_variant("AllTraffic", "m1")],
    }
    calls = _run(script, monkeypatch, config, ["m1"])
    update = next(p for name, p in calls if name == "UpdateEndpoint")
    assert update["DeploymentConfig"]["AutoRollbackConfiguration"]["Alarms"][0]["AlarmName"]
    assert update["DeploymentConfig"]["BlueGreenUpdatePolicy"]["TrafficRoutingConfiguration"]["Type"] == "CANARY"


def test_the_script_stops_on_an_endpoint_that_uses_inference_components(script, monkeypatch):
    variant = {"VariantName": "AllTraffic", "InitialInstanceCount": 1, "InstanceType": "ml.g5.xlarge"}
    config = {
        "EndpointConfigName": "cfg",
        "EndpointConfigArn": ARN + "endpoint-config/cfg",
        "CreationTime": 0,
        "ProductionVariants": [variant],
    }
    client = _client()
    stub = Stubber(client)
    stub.add_response("describe_endpoint", _endpoint("cfg"))
    stub.add_response("describe_endpoint_config", config)
    stub.activate()
    monkeypatch.setattr(boto3, "client", lambda *a, **k: client)
    with pytest.raises(SystemExit, match="inference components"):
        _execute(script)


def test_the_guide_uses_the_fields_the_collector_writes(guide):
    from datetime import date

    from src.eol.metadata import load_metadata
    from src.eol.scanner import scan_image

    record = scan_image(
        "763104351884.dkr.ecr.us-east-1.amazonaws.com/djl-inference:0.29.0-lmi10.0.0-cu124", date(2026, 11, 22), load_metadata()
    )
    for field in re.findall(r"^\| `(\w+)`(?:, `(\w+)`)? \|", guide, re.M):
        for name in filter(None, field):
            if name not in ("source_type", "source_name"):
                assert name in record, name


def test_the_guide_follows_the_repo_wording_rules(guide):
    assert "End of Life" not in guide and not re.search(r"(?<![A-Za-z0-9_`])EOL(?![A-Za-z0-9_])", guide)
    assert " — " not in guide and " – " not in guide
    assert not re.search(r"\bwill\b", guide, re.I)
    hosts = set(re.findall(r"https?://([^/\s)]+)", guide))
    assert hosts <= {"docs.aws.amazon.com", "aws.github.io"}, hosts


def test_the_guide_links_to_files_that_exist(guide):
    for target in re.findall(r"\]\((?!https?:)([^)#]+)", guide):
        assert (GUIDE.parent / target).exists(), target
