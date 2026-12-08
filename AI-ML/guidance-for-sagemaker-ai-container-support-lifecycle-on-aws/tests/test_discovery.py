# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

from src.collector.discovery import enumerate_images

DJL = "763104351884.dkr.ecr.us-east-1.amazonaws.com/djl-inference:0.36.0-lmi"
PT = "763104351884.dkr.ecr.us-east-1.amazonaws.com/pytorch-inference:2.6.0-gpu"


class FakePaginator:
    def __init__(self, pages, raise_exc=None):
        self._pages = pages
        self._raise = raise_exc

    def paginate(self, **kwargs):
        if self._raise:
            raise self._raise
        yield from self._pages


class FakeSM:
    def __init__(
        self,
        *,
        endpoints_pages=None,
        ic_pages=None,
        cluster_pages=None,
        endpoints=None,
        configs=None,
        models=None,
        ics=None,
        clusters=None,
        paginator_errors=None,
        model_errors=None,
        ic_errors=None,
        cluster_errors=None,
    ):
        self._pages = {
            "list_endpoints": endpoints_pages or [{"Endpoints": []}],
            "list_inference_components": ic_pages or [{"InferenceComponents": []}],
            "list_clusters": cluster_pages or [{"ClusterSummaries": []}],
        }
        self.endpoints = endpoints or {}
        self.configs = configs or {}
        self.models = models or {}
        self.ics = ics or {}
        self.clusters = clusters or {}
        self.paginator_errors = paginator_errors or {}
        self.model_errors = model_errors or set()
        self.ic_errors = ic_errors or set()
        self.cluster_errors = cluster_errors or set()

    def get_paginator(self, op):
        return FakePaginator(self._pages[op], self.paginator_errors.get(op))

    def describe_endpoint(self, EndpointName):
        return self.endpoints[EndpointName]

    def describe_endpoint_config(self, EndpointConfigName):
        return self.configs[EndpointConfigName]

    def describe_model(self, ModelName):
        if ModelName in self.model_errors:
            raise RuntimeError("describe_model denied")
        return self.models[ModelName]

    def describe_inference_component(self, InferenceComponentName):
        if InferenceComponentName in self.ic_errors:
            raise RuntimeError("describe_inference_component denied")
        return self.ics[InferenceComponentName]

    def describe_cluster(self, ClusterName):
        if ClusterName in self.cluster_errors:
            raise RuntimeError("describe_cluster denied")
        return self.clusters[ClusterName]


def test_endpoint_without_config_is_skipped():
    sm = FakeSM(
        endpoints_pages=[{"Endpoints": [{"EndpointName": "ep1"}]}],
        endpoints={"ep1": {}},  # no EndpointConfigName
    )
    res = enumerate_images(sm)
    assert res["images"] == []
    assert res["errors"] == []


def test_variant_without_model_is_skipped():
    sm = FakeSM(
        endpoints_pages=[{"Endpoints": [{"EndpointName": "ep1"}]}],
        endpoints={"ep1": {"EndpointConfigName": "cfg1"}},
        configs={"cfg1": {"ProductionVariants": [{"VariantName": "v1"}]}},  # no ModelName
    )
    res = enumerate_images(sm)
    assert res["images"] == []
    assert res["errors"] == []


def test_inference_component_error_recorded():
    sm = FakeSM(
        ic_pages=[{"InferenceComponents": [{"InferenceComponentName": "ic1"}]}],
        ic_errors={"ic1"},
    )
    res = enumerate_images(sm)
    assert res["images"] == []
    assert res["errors"][0]["source_type"] == "inference-component"
    assert res["errors"][0]["source_name"] == "ic1"


def test_cluster_error_recorded():
    sm = FakeSM(
        cluster_pages=[{"ClusterSummaries": [{"ClusterName": "hp1"}]}],
        cluster_errors={"hp1"},
    )
    res = enumerate_images(sm)
    assert res["images"] == []
    assert res["errors"][0]["source_type"] == "cluster"
    assert res["errors"][0]["source_name"] == "hp1"


def test_endpoint_image_resolved():
    sm = FakeSM(
        endpoints_pages=[{"Endpoints": [{"EndpointName": "ep1"}]}],
        endpoints={"ep1": {"EndpointConfigName": "cfg1"}},
        configs={"cfg1": {"ProductionVariants": [{"ModelName": "m1"}]}},
        models={"m1": {"PrimaryContainer": {"Image": DJL}}},
    )
    res = enumerate_images(sm)
    assert res["errors"] == []
    assert [i.image_uri for i in res["images"]] == [DJL]
    assert res["images"][0].source_type == "endpoint"
    assert res["images"][0].model_name == "m1"


def test_pagination_multiple_pages():
    sm = FakeSM(
        endpoints_pages=[
            {"Endpoints": [{"EndpointName": "ep1"}]},
            {"Endpoints": [{"EndpointName": "ep2"}]},
        ],
        endpoints={"ep1": {"EndpointConfigName": "c"}, "ep2": {"EndpointConfigName": "c"}},
        configs={"c": {"ProductionVariants": [{"ModelName": "m1"}]}},
        models={"m1": {"PrimaryContainer": {"Image": DJL}}},
    )
    res = enumerate_images(sm)
    assert len(res["images"]) == 2


def test_inference_component_container_and_model():
    sm = FakeSM(
        ic_pages=[
            {
                "InferenceComponents": [
                    {"InferenceComponentName": "ic1"},
                    {"InferenceComponentName": "ic2"},
                ]
            }
        ],
        ics={
            "ic1": {"Specification": {"Container": {"DeployedImage": {"SpecifiedImage": PT}}}},
            "ic2": {"Specification": {"ModelName": "m2"}},
        },
        models={"m2": {"Containers": [{"Image": DJL}]}},
    )
    res = enumerate_images(sm)
    assert sorted(i.image_uri for i in res["images"]) == sorted([PT, DJL])
    assert all(i.source_type == "inference-component" for i in res["images"])


def test_cluster_image_extracted_best_effort():
    sm = FakeSM(
        cluster_pages=[{"ClusterSummaries": [{"ClusterName": "hp1"}]}],
        clusters={"hp1": {"ClusterName": "hp1", "InstanceGroups": [{"ImageUri": DJL}]}},
    )
    res = enumerate_images(sm)
    assert [i.image_uri for i in res["images"]] == [DJL]
    assert res["images"][0].source_type == "cluster"


def test_partial_failure_recorded_and_continues():
    sm = FakeSM(
        endpoints_pages=[{"Endpoints": [{"EndpointName": "ep1"}]}],
        endpoints={"ep1": {"EndpointConfigName": "cfg1"}},
        configs={"cfg1": {"ProductionVariants": [{"ModelName": "m1"}]}},
        model_errors={"m1"},
        ic_pages=[{"InferenceComponents": [{"InferenceComponentName": "ic1"}]}],
        ics={"ic1": {"Specification": {"Container": {"DeployedImage": {"SpecifiedImage": PT}}}}},
    )
    res = enumerate_images(sm)
    assert [i.image_uri for i in res["images"]] == [PT]  # IC image still collected
    assert len(res["errors"]) == 1
    assert res["errors"][0]["source_type"] == "endpoint"
    assert res["errors"][0]["source_name"] == "ep1"


def test_stream_level_error_recorded():
    sm = FakeSM(paginator_errors={"list_endpoints": RuntimeError("AccessDenied")})
    res = enumerate_images(sm)
    assert res["images"] == []
    assert any(e["source_type"] == "endpoint" and "error" in e for e in res["errors"])


def _endpoint_with(config):
    return FakeSM(
        endpoints_pages=[{"Endpoints": [{"EndpointName": "ep1"}]}],
        endpoints={"ep1": {"EndpointConfigName": "cfg1"}},
        configs={"cfg1": config},
        models={"prod": {"PrimaryContainer": {"Image": DJL}}, "shadow": {"PrimaryContainer": {"Image": PT}}},
    )


def test_shadow_variant_image_is_found_and_labelled():
    sm = _endpoint_with(
        {"ProductionVariants": [{"ModelName": "prod"}], "ShadowProductionVariants": [{"ModelName": "shadow"}]}
    )
    res = enumerate_images(sm)
    assert res["errors"] == []
    found = {(i.source_type, i.image_uri, i.model_name) for i in res["images"]}
    assert found == {("endpoint", DJL, "prod"), ("endpoint-shadow", PT, "shadow")}
    assert {i.source_name for i in res["images"]} == {"ep1"}


def test_shadow_variant_with_the_same_image_as_production_is_reported_separately():
    sm = _endpoint_with(
        {"ProductionVariants": [{"ModelName": "prod"}], "ShadowProductionVariants": [{"ModelName": "prod"}]}
    )
    res = enumerate_images(sm)
    assert sorted(i.source_type for i in res["images"]) == ["endpoint", "endpoint-shadow"]


def test_config_without_shadow_variants_is_unchanged():
    res = enumerate_images(_endpoint_with({"ProductionVariants": [{"ModelName": "prod"}]}))
    assert [i.source_type for i in res["images"]] == ["endpoint"]


def test_shadow_variant_without_a_model_is_skipped():
    sm = _endpoint_with(
        {"ProductionVariants": [{"ModelName": "prod"}], "ShadowProductionVariants": [{"VariantName": "s"}]}
    )
    res = enumerate_images(sm)
    assert [i.source_type for i in res["images"]] == ["endpoint"]
    assert res["errors"] == []


def test_shadow_model_failure_is_recorded_without_losing_the_endpoint_error_shape():
    sm = _endpoint_with(
        {"ProductionVariants": [{"ModelName": "prod"}], "ShadowProductionVariants": [{"ModelName": "shadow"}]}
    )
    sm.model_errors = {"shadow"}
    res = enumerate_images(sm)
    # The whole endpoint is recorded as one error, as for a failing production model.
    assert [e["source_type"] for e in res["errors"]] == ["endpoint"]
    assert res["errors"][0]["source_name"] == "ep1"
    # The production image found before the failure is still reported.
    assert [(i.source_type, i.image_uri) for i in res["images"]] == [("endpoint", DJL)]


def _deployed(*images, shadow=()):
    """An endpoint description that reports the images it is running."""
    out = {
        "EndpointConfigName": "cfg1",
        "ProductionVariants": [{"VariantName": "v1", "DeployedImages": [{"SpecifiedImage": i} for i in images]}],
    }
    if shadow:
        out["ShadowProductionVariants"] = [
            {"VariantName": "s1", "DeployedImages": [{"SpecifiedImage": i} for i in shadow]}
        ]
    return out


def _cross_checked(described, config=None, models=None, model_errors=None):
    return FakeSM(
        endpoints_pages=[{"Endpoints": [{"EndpointName": "ep1"}]}],
        endpoints={"ep1": described},
        configs={"cfg1": config or {"ProductionVariants": [{"ModelName": "m1"}]}},
        models=models if models is not None else {"m1": {"PrimaryContainer": {"Image": DJL}}},
        model_errors=model_errors,
    )


def _found(res):
    return sorted((i.source_type, i.image_uri, i.found_via) for i in res["images"])


def test_an_image_both_paths_agree_on_is_one_record_marked_both():
    res = enumerate_images(_cross_checked(_deployed(DJL)))
    assert res["errors"] == []
    assert _found(res) == [("endpoint", DJL, "both")]
    assert res["images"][0].model_name == "m1"  # the model name from the configuration path is kept


def test_an_image_only_the_model_path_finds_is_marked_model():
    res = enumerate_images(_cross_checked({"EndpointConfigName": "cfg1"}))
    assert _found(res) == [("endpoint", DJL, "model")]


def test_an_image_only_the_endpoint_reports_is_found_without_a_configuration():
    # Before the cross-check this endpoint was skipped without a record.
    res = enumerate_images(_cross_checked({"ProductionVariants": [{"DeployedImages": [{"SpecifiedImage": PT}]}]}))
    assert res["errors"] == []
    assert _found(res) == [("endpoint", PT, "deployed-image")]


def test_a_running_image_that_differs_from_the_configuration_is_reported_alongside_it():
    # An update in progress: the endpoint still runs PT while its configuration names DJL.
    res = enumerate_images(_cross_checked(_deployed(PT)))
    assert _found(res) == [("endpoint", DJL, "model"), ("endpoint", PT, "deployed-image")]


def test_the_running_image_survives_a_failure_of_the_model_lookup():
    res = enumerate_images(_cross_checked(_deployed(DJL), model_errors={"m1"}))
    assert _found(res) == [("endpoint", DJL, "deployed-image")]
    assert [(e["source_type"], e["source_name"]) for e in res["errors"]] == [("endpoint", "ep1")]


def test_shadow_variants_are_cross_checked_too():
    res = enumerate_images(
        _cross_checked(
            _deployed(DJL, shadow=[PT]),
            config={"ProductionVariants": [{"ModelName": "m1"}], "ShadowProductionVariants": [{"ModelName": "m2"}]},
            models={"m1": {"PrimaryContainer": {"Image": DJL}}, "m2": {"PrimaryContainer": {"Image": PT}}},
        )
    )
    assert _found(res) == [("endpoint", DJL, "both"), ("endpoint-shadow", PT, "both")]


def test_two_variants_running_one_image_are_one_record():
    described = {
        "EndpointConfigName": "cfg1",
        "ProductionVariants": [
            {"VariantName": "a", "DeployedImages": [{"SpecifiedImage": DJL}]},
            {"VariantName": "b", "DeployedImages": [{"SpecifiedImage": DJL}]},
        ],
    }
    config = {"ProductionVariants": [{"ModelName": "m1"}, {"ModelName": "m1"}]}
    res = enumerate_images(_cross_checked(described, config=config))
    assert _found(res) == [("endpoint", DJL, "both")]


def test_a_resolved_digest_without_a_specified_image_is_ignored():
    # A digest carries no version, so it cannot be dated. Nothing is invented from it.
    described = {"ProductionVariants": [{"DeployedImages": [{"ResolvedImage": DJL + "@sha256:abc"}]}]}
    res = enumerate_images(_cross_checked(described))
    assert res["images"] == [] and res["errors"] == []


def _component(description):
    return FakeSM(
        ic_pages=[{"InferenceComponents": [{"InferenceComponentName": "ic1"}]}],
        ics={"ic1": description},
    )


def test_a_component_with_no_image_is_reported_instead_of_dropped():
    # Still being created: the container has no deployed image yet.
    res = enumerate_images(_component({"InferenceComponentStatus": "Creating", "Specification": {"Container": {}}}))
    assert res["errors"] == []
    (found,) = res["images"]
    assert (found.source_type, found.source_name, found.image_uri) == ("inference-component", "ic1", None)
    assert found.detail == "component status: Creating"


def test_the_status_of_a_component_with_no_image_tells_a_failure_from_a_wait():
    res = enumerate_images(_component({"InferenceComponentStatus": "Failed", "Specification": {}}))
    assert res["images"][0].detail == "component status: Failed"


def test_a_component_with_no_image_and_no_status_still_gets_a_record():
    (found,) = enumerate_images(_component({"Specification": {}}))["images"]
    assert found.image_uri is None and found.detail is None


def test_an_adapter_component_is_not_reported_because_its_base_component_carries_the_image():
    res = enumerate_images(_component({"Specification": {"BaseInferenceComponentName": "base"}}))
    assert res["images"] == [] and res["errors"] == []


def test_an_adapter_is_skipped_but_its_base_component_is_still_scanned():
    sm = FakeSM(
        ic_pages=[{"InferenceComponents": [{"InferenceComponentName": "base"}, {"InferenceComponentName": "adapter"}]}],
        ics={
            "base": {"Specification": {"Container": {"DeployedImage": {"SpecifiedImage": DJL}}}},
            "adapter": {"Specification": {"BaseInferenceComponentName": "base"}},
        },
    )
    assert [(i.source_name, i.image_uri) for i in enumerate_images(sm)["images"]] == [("base", DJL)]


def test_a_component_with_an_image_gets_no_extra_record():
    desc = {"InferenceComponentStatus": "InService", "Specification": {"Container": {"DeployedImage": {"SpecifiedImage": PT}}}}
    assert [i.image_uri for i in enumerate_images(_component(desc))["images"]] == [PT]


def test_a_component_whose_model_lookup_fails_is_an_error_not_an_unknown_record():
    sm = _component({"Specification": {"ModelName": "m2"}})
    sm.model_errors = {"m2"}
    res = enumerate_images(sm)
    assert res["images"] == []
    assert [e["source_name"] for e in res["errors"]] == ["ic1"]

class _Unsupported(Exception):
    def __init__(self, code):
        super().__init__(f"An error occurred ({code}) when calling the ListClusters operation")
        self.response = {"Error": {"Code": code}}


class _SmWithoutHyperPod:
    """A client for a Region that has SageMaker AI endpoints but no HyperPod."""

    def __init__(self, code="UnknownOperationException"):
        self.code = code

    def get_paginator(self, name):
        code = self.code

        class _Pages:
            def paginate(self):
                if name == "list_clusters":
                    raise _Unsupported(code)
                return iter([{}])

        return _Pages()


def test_a_region_without_hyperpod_is_not_an_error():
    result = enumerate_images(_SmWithoutHyperPod())
    assert result == {"images": [], "errors": []}


def test_a_real_cluster_error_is_still_reported():
    result = enumerate_images(_SmWithoutHyperPod("AccessDeniedException"))
    assert [e["source_type"] for e in result["errors"]] == ["cluster"]
    assert "AccessDeniedException" in result["errors"][0]["error"]
