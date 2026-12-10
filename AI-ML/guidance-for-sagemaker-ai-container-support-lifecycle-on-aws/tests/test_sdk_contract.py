# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Run discovery against the real boto3 SageMaker client with a stubbed transport.

The other discovery tests use hand-written fakes, which can drift from what the
service returns. Here the SDK validates every response against the service model
(botocore ``Stubber``), so a field name the API does not return fails the test.
Every call discovery makes is recorded too. No network and no credentials.
"""

from datetime import date, datetime, timezone

import boto3
import pytest
from botocore import UNSIGNED
from botocore.config import Config
from botocore.stub import Stubber
from cfn_loader import find_statements, load_template

from src.collector.discovery import enumerate_images
from src.eol.metadata import load_metadata
from src.eol.scanner import scan_image

T = datetime(2026, 1, 1, tzinfo=timezone.utc)
ARN = "arn:aws:sagemaker:us-east-1:123456789012"
AWS = "763104351884"
DLC = f"{AWS}.dkr.ecr.us-east-1.amazonaws.com/djl-inference:0.29.0-lmi10.0.0-cu124"
OTHER = f"{AWS}.dkr.ecr.us-east-1.amazonaws.com/pytorch-inference:2.6.0-gpu-py312"
OWN = "123456789012.dkr.ecr.us-east-1.amazonaws.com/djl-inference:0.29.0-lmi10.0.0-cu124"


class Stubbed:
    """A real SageMaker client whose responses are queued, validated, and recorded."""

    def __init__(self):
        self.client = boto3.client("sagemaker", region_name="us-east-1", config=Config(signature_version=UNSIGNED))
        self.stubber = Stubber(self.client)
        self.operations: list[str] = []
        # The stubber answers a call at "before-call", before any handler of ours could run, so
        # record earlier, when the request parameters are built.
        self.client.meta.events.register("before-parameter-build.sagemaker", self._record)

    def _record(self, model, **kwargs):
        self.operations.append(model.name)

    def queue(self, method, response, **expected):
        self.stubber.add_response(method, response, expected or None)
        return self

    def run(self):
        with self.stubber:
            result = enumerate_images(self.client)
        self.stubber.assert_no_pending_responses()
        return result


def endpoint_summary(name, status="InService"):
    return {
        "EndpointName": name,
        "EndpointArn": f"{ARN}:endpoint/{name}",
        "CreationTime": T,
        "LastModifiedTime": T,
        "EndpointStatus": status,
    }


def variant_status(name, images):
    """A variant as DescribeEndpoint reports it, with the images it runs."""
    return {
        "VariantName": name,
        "DeployedImages": [
            {"SpecifiedImage": i, "ResolvedImage": f"{i.split(':')[0]}@sha256:{'a' * 64}", "ResolutionTime": T}
            for i in images
        ],
    }


def endpoint(name, config=None, status="InService", deployed=(), shadow_deployed=()):
    out = endpoint_summary(name, status)
    if config:
        out["EndpointConfigName"] = config
    if status == "Failed":
        out["FailureReason"] = "The container did not pass the health check."
    if deployed:
        out["ProductionVariants"] = [variant_status("prod0", deployed)]
    if shadow_deployed:
        out["ShadowProductionVariants"] = [variant_status("shadow0", shadow_deployed)]
    return out


def endpoint_config(name, production, shadow=()):
    out = {
        "EndpointConfigName": name,
        "EndpointConfigArn": f"{ARN}:endpoint-config/{name}",
        "CreationTime": T,
        "ProductionVariants": [{"VariantName": f"prod{i}", "ModelName": m} for i, m in enumerate(production)],
    }
    if shadow:
        out["ShadowProductionVariants"] = [{"VariantName": f"shadow{i}", "ModelName": m} for i, m in enumerate(shadow)]
    return out


def model(name, image):
    return {"ModelName": name, "ModelArn": f"{ARN}:model/{name}", "CreationTime": T, "PrimaryContainer": {"Image": image}}


def component_summary(name):
    return {
        "InferenceComponentName": name,
        "InferenceComponentArn": f"{ARN}:inference-component/{name}",
        "EndpointArn": f"{ARN}:endpoint/ep",
        "EndpointName": "ep",
        "VariantName": "AllTraffic",
        "CreationTime": T,
        "LastModifiedTime": T,
    }


def component(name, specification):
    return {
        "InferenceComponentName": name,
        "InferenceComponentArn": f"{ARN}:inference-component/{name}",
        "EndpointName": "ep",
        "EndpointArn": f"{ARN}:endpoint/ep",
        "CreationTime": T,
        "LastModifiedTime": T,
        "Specification": specification,
    }


def no_components(s):
    return s.queue("list_inference_components", {"InferenceComponents": []})


def no_clusters(s):
    return s.queue("list_clusters", {"ClusterSummaries": []})


def one_endpoint(s, name="ep1", config="cfg1", status="InService", **deployed):
    s.queue("list_endpoints", {"Endpoints": [endpoint_summary(name, status)]})
    s.queue("describe_endpoint", endpoint(name, config, status, **deployed))


class TestEndpoints:
    def test_a_failed_endpoint_is_listed_and_its_image_is_read(self):
        # A container that fails its health check leaves the endpoint Failed, but the
        # endpoint still has a configuration and a model, so its image is still known.
        s = Stubbed()
        one_endpoint(s, status="Failed")
        s.queue("describe_endpoint_config", endpoint_config("cfg1", ["m1"]))
        s.queue("describe_model", model("m1", OWN))
        no_components(s)
        no_clusters(s)
        result = s.run()
        assert result["errors"] == []
        assert [(i.source_type, i.image_uri) for i in result["images"]] == [("endpoint", OWN)]

    def test_an_endpoint_with_no_configuration_name_is_skipped_without_an_error(self):
        # Pins today's behavior. The API does not require EndpointConfigName in the response,
        # and when it is absent the endpoint is skipped and nothing is recorded.
        s = Stubbed()
        one_endpoint(s, config=None)
        no_components(s)
        no_clusters(s)
        result = s.run()
        assert result["images"] == []
        assert result["errors"] == []

    def test_shadow_variants_are_read_with_the_field_name_the_api_returns(self):
        s = Stubbed()
        one_endpoint(s)
        s.queue("describe_endpoint_config", endpoint_config("cfg1", ["prod"], shadow=["shadow"]))
        s.queue("describe_model", model("prod", DLC))
        s.queue("describe_model", model("shadow", OTHER))
        no_components(s)
        no_clusters(s)
        result = s.run()
        assert result["errors"] == []
        assert {(i.source_type, i.image_uri) for i in result["images"]} == {
            ("endpoint", DLC),
            ("endpoint-shadow", OTHER),
        }

    def test_pagination_follows_the_next_token(self):
        s = Stubbed()
        s.queue("list_endpoints", {"Endpoints": [endpoint_summary("a")], "NextToken": "t1"})
        s.queue("describe_endpoint", endpoint("a", "cfg-a"))
        s.queue("describe_endpoint_config", endpoint_config("cfg-a", ["ma"]))
        s.queue("describe_model", model("ma", DLC))
        s.queue("list_endpoints", {"Endpoints": [endpoint_summary("b")]}, NextToken="t1")
        s.queue("describe_endpoint", endpoint("b", "cfg-b"))
        s.queue("describe_endpoint_config", endpoint_config("cfg-b", ["mb"]))
        s.queue("describe_model", model("mb", OTHER))
        no_components(s)
        no_clusters(s)
        result = s.run()
        assert result["errors"] == []
        assert sorted(i.source_name for i in result["images"]) == ["a", "b"]


class TestEndpointCrossCheck:
    """The endpoint's own report of what it runs, read through the real SDK shapes."""

    def test_the_deployed_image_and_the_model_agree(self):
        s = Stubbed()
        one_endpoint(s, deployed=[DLC])
        s.queue("describe_endpoint_config", endpoint_config("cfg1", ["m1"]))
        s.queue("describe_model", model("m1", DLC))
        no_components(s)
        no_clusters(s)
        result = s.run()
        assert result["errors"] == []
        assert [(i.source_type, i.image_uri, i.found_via) for i in result["images"]] == [("endpoint", DLC, "both")]

    def test_an_endpoint_with_no_configuration_name_is_found_through_its_deployed_image(self):
        s = Stubbed()
        one_endpoint(s, config=None, deployed=[OTHER])
        no_components(s)
        no_clusters(s)
        result = s.run()
        assert [(i.image_uri, i.found_via) for i in result["images"]] == [(OTHER, "deployed-image")]

    def test_a_shadow_variants_deployed_image_is_read(self):
        s = Stubbed()
        one_endpoint(s, config=None, shadow_deployed=[OTHER])
        no_components(s)
        no_clusters(s)
        result = s.run()
        assert [(i.source_type, i.image_uri) for i in result["images"]] == [("endpoint-shadow", OTHER)]


class TestInferenceComponents:
    def test_a_component_with_a_direct_container_image_is_found(self):
        # In a DescribeInferenceComponent response the image is Container.DeployedImage.SpecifiedImage.
        # (Image is the name on the create request, not on the response.)
        s = Stubbed()
        s.queue("list_endpoints", {"Endpoints": []})
        s.queue("list_inference_components", {"InferenceComponents": [component_summary("ic1")]})
        s.queue(
            "describe_inference_component",
            component("ic1", {"Container": {"DeployedImage": {"SpecifiedImage": DLC, "ResolvedImage": DLC + "@sha256:abc"}}}),
        )
        no_clusters(s)
        result = s.run()
        assert result["errors"] == []
        assert [(i.source_type, i.source_name, i.image_uri) for i in result["images"]] == [
            ("inference-component", "ic1", DLC)
        ]

    def test_a_component_that_references_a_model_resolves_through_the_model(self):
        s = Stubbed()
        s.queue("list_endpoints", {"Endpoints": []})
        s.queue("list_inference_components", {"InferenceComponents": [component_summary("ic2")]})
        s.queue("describe_inference_component", component("ic2", {"ModelName": "m2"}))
        s.queue("describe_model", model("m2", OTHER))
        no_clusters(s)
        result = s.run()
        assert result["errors"] == []
        assert [(i.source_name, i.model_name, i.image_uri) for i in result["images"]] == [("ic2", "m2", OTHER)]


class TestInferenceComponentsWithoutAnImage:
    """Components that report no image still appear, with their real status, except adapters."""

    @staticmethod
    def described(name, status, specification):
        out = component(name, specification)
        out["InferenceComponentStatus"] = status
        return out

    def run_one(self, description):
        s = Stubbed()
        s.queue("list_endpoints", {"Endpoints": []})
        s.queue("list_inference_components", {"InferenceComponents": [component_summary("ic1")]})
        s.queue("describe_inference_component", description)
        no_clusters(s)
        return s.run()

    def test_a_component_still_being_created_is_reported_with_its_status(self):
        result = self.run_one(self.described("ic1", "Creating", {"Container": {}}))
        assert result["errors"] == []
        (found,) = result["images"]
        assert (found.image_uri, found.detail) == (None, "component status: Creating")

    def test_a_failed_component_is_reported_with_its_status(self):
        result = self.run_one(self.described("ic1", "Failed", {}))
        assert result["images"][0].detail == "component status: Failed"

    def test_an_adapter_is_not_reported(self):
        result = self.run_one(self.described("ic1", "InService", {"BaseInferenceComponentName": "base"}))
        assert result["images"] == [] and result["errors"] == []

    def test_the_record_for_a_component_without_an_image_is_unknown_with_a_reason(self):
        (image,) = self.run_one(self.described("ic1", "Creating", {"Container": {}}))["images"]
        record = scan_image(image.image_uri, date(2026, 11, 20), load_metadata())
        assert (record["band"], record["reason"], record["recommended_target"]) == ("UNKNOWN", "no-image-found", None)


class TestEndToEnd:
    def test_an_image_in_your_own_registry_is_unknown_even_with_a_dlc_repository_name(self):
        s = Stubbed()
        one_endpoint(s, status="Failed")
        s.queue("describe_endpoint_config", endpoint_config("cfg1", ["m1"]))
        s.queue("describe_model", model("m1", OWN))
        no_components(s)
        no_clusters(s)
        (image,) = s.run()["images"]
        record = scan_image(image.image_uri, date(2026, 11, 20), load_metadata())
        assert record["band"] == "UNKNOWN"
        assert record["reason"] == "not-aws-dlc"
        assert record["recommended_target"] is None

    def test_an_aws_image_on_the_same_kind_of_endpoint_gets_a_verdict(self):
        s = Stubbed()
        one_endpoint(s)
        s.queue("describe_endpoint_config", endpoint_config("cfg1", ["m1"]))
        s.queue("describe_model", model("m1", DLC))
        no_components(s)
        no_clusters(s)
        (image,) = s.run()["images"]
        record = scan_image(image.image_uri, date(2026, 11, 20), load_metadata())
        assert (record["band"], record["reason"]) == ("PAST_EOL", None)


class TestPermissions:
    @staticmethod
    def every_operation():
        """One scenario that makes every call discovery can make."""
        s = Stubbed()
        one_endpoint(s)
        s.queue("describe_endpoint_config", endpoint_config("cfg1", ["prod"], shadow=["shadow"]))
        s.queue("describe_model", model("prod", DLC))
        s.queue("describe_model", model("shadow", OTHER))
        s.queue("list_inference_components", {"InferenceComponents": [component_summary("ic1")]})
        s.queue("describe_inference_component", component("ic1", {"ModelName": "m2"}))
        s.queue("describe_model", model("m2", DLC))
        s.queue(
            "list_clusters",
            {"ClusterSummaries": [{"ClusterArn": f"{ARN}:cluster/c1", "ClusterName": "c1", "CreationTime": T, "ClusterStatus": "InService"}]},
        )
        s.queue("describe_cluster", {"ClusterArn": f"{ARN}:cluster/c1", "ClusterStatus": "InService", "InstanceGroups": []})
        assert s.run()["errors"] == []
        return s.operations

    def test_discovery_makes_every_call_the_scenario_covers_and_only_reads(self):
        operations = set(self.every_operation())
        # A guard against recording nothing, which would let the checks below pass for no reason.
        assert operations == {
            "ListEndpoints",
            "DescribeEndpoint",
            "DescribeEndpointConfig",
            "DescribeModel",
            "ListInferenceComponents",
            "DescribeInferenceComponent",
            "ListClusters",
            "DescribeCluster",
        }
        assert all(op.startswith(("List", "Describe")) for op in operations)

    @pytest.mark.parametrize("path", ["template.yaml", "template-organization.yaml", "deployment/spoke-role.yaml"])
    def test_each_role_grants_exactly_the_calls_discovery_makes(self, path):
        needed = {f"sagemaker:{op}" for op in self.every_operation()}
        statements = find_statements(load_template(path), "SageMakerReadOnly")
        assert statements, f"{path} has no SageMakerReadOnly statement"
        granted = {action for statement in statements for action in statement["Action"]}
        assert needed <= granted, f"missing in {path}: {sorted(needed - granted)}"
        assert granted <= needed, f"unused grants in {path}: {sorted(granted - needed)}"
