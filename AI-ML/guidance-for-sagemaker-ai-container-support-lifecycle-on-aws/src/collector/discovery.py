# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Enumerate live SageMaker DLC container images for one account/Region.

Read-only. Every ``list*`` call paginates to completion. Images are resolved
from three sources:

  * endpoints            list_endpoints -> describe_endpoint, read two ways and
                         cross-checked: the images the endpoint reports as deployed,
                         and describe_endpoint_config -> describe_model. Both cover
                         production and shadow variants.
  * inference components list_inference_components ->
                         describe_inference_component (container or model)
  * HyperPod clusters    list_clusters -> describe_cluster (best-effort image
                         extraction; clusters rarely expose a DLC image directly)

Per-resource failures are tolerated and collected, so one bad endpoint never
sinks the whole enumeration.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, replace
from typing import Any

_ECR_IMAGE_RE = re.compile(r"\d{12}\.dkr\.ecr\.[a-z0-9-]+\.amazonaws\.com/[^\s\"']+")


@dataclass(frozen=True)
class ImageSource:
    """A container image URI and the resource it was found on.

    ``image_uri`` is ``None`` when the resource exists but reports no image, so that the gap is
    reported as an unknown result and not silently dropped.
    """

    image_uri: str | None
    source_type: str
    source_name: str
    model_name: str | None = None
    # For endpoints: which path found the image. "deployed-image" is what the endpoint reports
    # running, "model" is what its configuration points to, and "both" means the two agree.
    found_via: str | None = None
    # A short note on why there is no image, such as the status of an inference component.
    detail: str | None = None


def _model_images(sm: Any, model_name: str) -> list[str]:
    model = sm.describe_model(ModelName=model_name)
    images: list[str] = []
    primary = model.get("PrimaryContainer") or {}
    if primary.get("Image"):
        images.append(primary["Image"])
    for container in model.get("Containers") or []:
        if container.get("Image"):
            images.append(container["Image"])
    return images


_VARIANT_KEYS = (("ProductionVariants", "endpoint"), ("ShadowProductionVariants", "endpoint-shadow"))


def _deployed_images(described: dict[str, Any]) -> list[tuple[str, str]]:
    """``(source type, image)`` pairs the endpoint reports as deployed.

    ``SpecifiedImage`` is the tag form, which the scanner can parse. ``ResolvedImage`` is a
    digest, which carries no version.
    """
    pairs: list[tuple[str, str]] = []
    for key, source_type in _VARIANT_KEYS:
        for variant in described.get(key) or []:
            for deployed in variant.get("DeployedImages") or []:
                if deployed.get("SpecifiedImage"):
                    pairs.append((source_type, deployed["SpecifiedImage"]))
    return pairs


def _add_cross_checked(found: dict[tuple[str, str], ImageSource], source: ImageSource) -> None:
    """Add an image, merging with the same image found by the other path.

    One record per endpoint, source type, and image: two variants running one image are one
    finding, and the image seen by both paths is not counted twice.
    """
    key = (source.source_type, source.image_uri)
    existing = found.get(key)
    if existing is None:
        found[key] = source
        return
    found[key] = replace(
        existing,
        model_name=existing.model_name or source.model_name,
        found_via=existing.found_via if existing.found_via == source.found_via else "both",
    )


def _endpoint_images(sm: Any) -> tuple[list[ImageSource], list[dict[str, str]]]:
    images: list[ImageSource] = []
    errors: list[dict[str, str]] = []
    for page in sm.get_paginator("list_endpoints").paginate():
        for endpoint in page.get("Endpoints", []):
            name = endpoint.get("EndpointName")
            found: dict[tuple[str, str], ImageSource] = {}
            try:
                described = sm.describe_endpoint(EndpointName=name)
                # What the endpoint reports as running. It does not depend on the configuration
                # or the model still existing, so it survives a failure of the second path.
                for source_type, image in _deployed_images(described):
                    _add_cross_checked(found, ImageSource(image, source_type, name, None, "deployed-image"))
                config_name = described.get("EndpointConfigName")
                if config_name:
                    config = sm.describe_endpoint_config(EndpointConfigName=config_name)
                    # Shadow variants run real containers on replicated traffic, so they are as
                    # exposed to missing patches as production ones. They get their own source
                    # type, which keeps their alert state separate even when a shadow variant
                    # uses the same image as a production variant.
                    for key, source_type in _VARIANT_KEYS:
                        for variant in config.get(key, []):
                            model_name = variant.get("ModelName")
                            if not model_name:
                                continue
                            for image in _model_images(sm, model_name):
                                _add_cross_checked(
                                    found, ImageSource(image, source_type, name, model_name, "model")
                                )
            except Exception as exc:  # noqa: BLE001 - partial-failure tolerance
                errors.append({"source_type": "endpoint", "source_name": name, "error": str(exc)})
            # Images found before a failure are still reported.
            images.extend(found.values())
    return images, errors


def _inference_component_images(sm: Any) -> tuple[list[ImageSource], list[dict[str, str]]]:
    images: list[ImageSource] = []
    errors: list[dict[str, str]] = []
    for page in sm.get_paginator("list_inference_components").paginate():
        for component in page.get("InferenceComponents", []):
            name = component.get("InferenceComponentName")
            try:
                described = sm.describe_inference_component(InferenceComponentName=name)
                spec = described.get("Specification") or {}
                container = spec.get("Container") or {}
                found: list[ImageSource] = []
                # A described component carries its image at Container.DeployedImage. The field
                # "Image" exists only on the create request, never on this response.
                image = (container.get("DeployedImage") or {}).get("SpecifiedImage")
                if image:
                    found.append(ImageSource(image, "inference-component", name))
                model_name = spec.get("ModelName")
                if model_name:
                    for model_image in _model_images(sm, model_name):
                        found.append(ImageSource(model_image, "inference-component", name, model_name))
                if found:
                    images.extend(found)
                elif spec.get("BaseInferenceComponentName"):
                    # An adapter runs inside its base component and has no container of its own.
                    # The base component is listed on its own and is scanned there.
                    continue
                else:
                    # Nothing says what this component runs, so say so. A component that is still
                    # being created has no image yet, and one that failed may never have had one.
                    status = described.get("InferenceComponentStatus")
                    detail = f"component status: {status}" if status else None
                    images.append(ImageSource(None, "inference-component", name, detail=detail))
            except Exception as exc:  # noqa: BLE001 - partial-failure tolerance
                errors.append(
                    {"source_type": "inference-component", "source_name": name, "error": str(exc)}
                )
    return images, errors


def _cluster_images(sm: Any) -> tuple[list[ImageSource], list[dict[str, str]]]:
    images: list[ImageSource] = []
    errors: list[dict[str, str]] = []
    for page in sm.get_paginator("list_clusters").paginate():
        for cluster in page.get("ClusterSummaries", []):
            name = cluster.get("ClusterName")
            try:
                described = sm.describe_cluster(ClusterName=name)
                found = sorted(set(_ECR_IMAGE_RE.findall(json.dumps(described, default=str))))
                images.extend(ImageSource(image, "cluster", name) for image in found)
            except Exception as exc:  # noqa: BLE001 - partial-failure tolerance
                errors.append({"source_type": "cluster", "source_name": name, "error": str(exc)})
    return images, errors


def _error_code(exc: Exception) -> str | None:
    """The AWS error code of an SDK exception, without importing the SDK here."""
    return getattr(exc, "response", {}).get("Error", {}).get("Code")
def enumerate_images(sm: Any) -> dict[str, Any]:
    """Return ``{"images": [ImageSource...], "errors": [...]}`` for one client.

    A failure enumerating one source (e.g. an AccessDenied on a ``list*`` call)
    is recorded and the other sources still run.
    """
    images: list[ImageSource] = []
    errors: list[dict[str, str]] = []
    streams = (
        ("endpoint", _endpoint_images),
        ("inference-component", _inference_component_images),
        ("cluster", _cluster_images),
    )
    for label, fn in streams:
        try:
            found, errs = fn(sm)
            images.extend(found)
            errors.extend(errs)
        except Exception as exc:  # noqa: BLE001 - one source failing must not sink the rest
            if label == "cluster" and _error_code(exc) == "UnknownOperationException":
                continue  # HyperPod is not offered in this Region, so there are no clusters to read
            errors.append({"source_type": label, "error": str(exc)})
    return {"images": images, "errors": errors}
