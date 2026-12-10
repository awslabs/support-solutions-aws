# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Tie the resolver, metadata lookup, and classifier into one per-image scan.

``scan_image`` is the single deterministic entry point the collector calls for
each enumerated image: parse the URI, confirm the image comes from the AWS
Deep Learning Containers registry, look up its End of Life (EOL) date, compute
days to EOL (with the staleness guard), classify into a band, and return one
flat record carrying the audit trail alongside the verdict.

The EOL date comes from the published EOL date when the AWS Deep
Learning Containers support policy lists the framework version. Otherwise it is
an estimate from the release date: plus 365 days, the SageMaker prebuilt image
support window, or plus the months the data gives for the framework (DJL-LMI).

An image only receives a verdict when it is a recognized AWS container with a
dated version. Everything else is ``UNKNOWN`` and the record's ``reason`` says
why, so a customer's own image is never reported as past EOL or supported.

Pure: no network, no clock reads except the ``now`` passed in. Intra-package
relative imports keep this working whether the package is imported as ``eol``
(in the deployed Lambda) or ``src.eol`` (in tests).
"""

from __future__ import annotations

import re
from datetime import date
from typing import Any

from .classifier import DEFAULT_RUNWAY_DAYS, classify
from .metadata import Metadata
from .resolver import compute_eol, days_until_eol_date, parse_image_uri

# Why a record is UNKNOWN. ``None`` on a record means it received a verdict.
REASON_NO_IMAGE = "no-image-found"
REASON_UNPARSED = "unparsed-image"
REASON_NOT_AWS_DLC = "not-aws-dlc"
REASON_REGISTRY_UNVERIFIED = "registry-unverified"
REASON_NEURON = "neuron-unverified"
REASON_FRAMEWORK_NOT_TRACKED = "framework-not-tracked"
REASON_VERSION_NOT_IN_SNAPSHOT = "version-not-in-snapshot"
REASON_STALE_METADATA = "stale-metadata"

_NOT_JUDGED = {REASON_NO_IMAGE, REASON_UNPARSED, REASON_NOT_AWS_DLC, REASON_REGISTRY_UNVERIFIED, REASON_NEURON}

EOL_SOURCE_PUBLISHED = "published-eol"
EOL_SOURCE_RELEASE_PLUS_365 = "release+365"
# Estimate for a framework whose support window the data states in months, for example "release+6mo".
EOL_SOURCE_RELEASE_PLUS_MONTHS = "release+{months}mo"


def _numbers(text: str | None) -> tuple[int, ...]:
    return tuple(int(n) for n in re.findall(r"\d+", text or ""))


def _is_not_a_downgrade(target: str | None, version: str | None, lmi_version: str | None) -> bool:
    """True unless ``target`` is older than the image, so we never suggest a downgrade.

    The recommended target is a per-framework snapshot value, and it can lag the
    published support table. An image already beyond it gets no target; one at it
    keeps the target, which confirms the image is on the recommended version.
    """
    if not target:
        return False
    if lmi_version:
        match = re.search(r"lmi(\d+(?:\.\d+)*)", target)
        return bool(match) and _numbers(match.group(1)) >= _numbers(lmi_version)
    if not version:
        return True
    return _numbers(target) >= _numbers(version)


def _recommended_image(ref: Any, repository: str | None, tags: list[str]) -> str | None:
    """The image URI to move to, in the same account and Region as the current image.

    The tag must match the current image's hardware: CPU for a CPU tag, GPU otherwise. Tags with the
    ``-sagemaker`` suffix, which include the SageMaker inference toolkit, are preferred. The result is
    ``None`` unless exactly one tag fits, so the Guidance never guesses between several images.
    """
    if not (ref and repository and tags):
        return None
    current = ref.tag.lower()
    is_cpu = "cpu" in current
    if not is_cpu and "gpu" not in current and not re.search(r"cu\d+", current):
        return None
    fits = [t for t in tags if ("cpu" in t.lower()) == is_cpu]
    fits = [t for t in fits if t.endswith("-sagemaker")] or fits
    if len(fits) != 1:
        return None
    return f"{ref.account}.dkr.ecr.{ref.region}.amazonaws.com/{repository}:{fits[0]}"
def _is_neuron(tag: str | None) -> bool:
    """AWS Neuron images follow a different support path from the 365-day window."""
    return "neuron" in (tag or "").lower()


def scan_image(
    uri: str | None,
    now: date,
    metadata: Metadata,
    *,
    runway_days: int = DEFAULT_RUNWAY_DAYS,
    metadata_max_age_days: int = 30,
) -> dict[str, Any]:
    """Resolve, classify, and audit a single container image URI.

    Returns a flat record. Images that are not recognized AWS containers,
    unknown framework/version, Neuron images, and stale metadata all resolve to
    the ``UNKNOWN`` band (never a false ``SUPPORTED`` or ``PAST_EOL``) with a
    ``reason``. ``account``/``region``/``framework``/``version``/``tag`` are
    ``None`` when the URI is not a recognizable ECR URI.
    """
    ref = parse_image_uri(uri)
    framework = ref.framework if ref else None
    version = ref.version if ref else None
    lmi_version = ref.lmi_version if ref else None

    release_date: date | None = None
    eol_date: date | None = None
    eol_source: str | None = None
    reason: str | None = None

    if not uri:
        reason = REASON_NO_IMAGE
    elif ref is None:
        reason = REASON_UNPARSED
    else:
        registry = metadata.registry_status(ref.account, ref.region)
        if registry == "not-aws-dlc":
            reason = REASON_NOT_AWS_DLC
        elif registry == "registry-unverified":
            reason = REASON_REGISTRY_UNVERIFIED
        elif _is_neuron(ref.tag):
            reason = REASON_NEURON

    if reason is None:
        published = metadata.lookup_published_support(framework, version)
        if published is not None:
            release_date, eol_date = published
            eol_source = EOL_SOURCE_PUBLISHED
        else:
            release_date = metadata.lookup_release_date(framework, version, lmi_version)
            if release_date is not None:
                months = metadata.support_months(framework)
                eol_date = compute_eol(release_date, months)
                eol_source = (
                    EOL_SOURCE_RELEASE_PLUS_MONTHS.format(months=months) if months else EOL_SOURCE_RELEASE_PLUS_365
                )
        if eol_date is None:
            reason = (
                REASON_VERSION_NOT_IN_SNAPSHOT
                if framework in metadata.frameworks
                else REASON_FRAMEWORK_NOT_TRACKED
            )

    dte = days_until_eol_date(
        eol_date,
        now,
        metadata_snapshot_date=metadata.snapshot_date,
        metadata_max_age_days=metadata_max_age_days,
    )
    if reason is None and dte is None:
        reason = REASON_STALE_METADATA

    # Never suggest an upgrade target for an image we declined to judge: it is
    # either not an AWS container or follows a different support path.
    target = metadata.recommended_target(framework, lmi_version) if reason not in _NOT_JUDGED else None
    target = target if _is_not_a_downgrade(target, version, lmi_version) else None
    verdict = classify(dte, runway_days=runway_days, recommended_target=target)
    # A notice applies only to an image that received a verdict.
    caveat = metadata.lookup_caveat(framework, version, ref.tag if ref else None) if reason is None else None
    # Name the image only when there is something to act on.
    repository, tags = metadata.recommended_images(framework)
    image = _recommended_image(ref, repository, tags) if target and verdict["band"] in ("PAST_EOL", "RUNWAY") else None
    return {
        "image_uri": uri,
        "account": ref.account if ref else None,
        "region": ref.region if ref else None,
        "framework": framework,
        "version": version,
        "lmi_version": lmi_version,
        "tag": ref.tag if ref else None,
        "release_date": release_date.isoformat() if release_date else None,
        "eol_date": eol_date.isoformat() if eol_date else None,
        "eol_source": eol_source,
        "reason": reason,
        "metadata_snapshot_date": metadata.snapshot_date.isoformat(),
        **verdict,  # band, color, days_to_eol, action, recommended_target
        "recommended_image": image,
        "caveat": caveat,
    }
