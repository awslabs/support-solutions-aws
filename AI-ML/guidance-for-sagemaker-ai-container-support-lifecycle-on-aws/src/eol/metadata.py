# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Load the bundled DLC available-images metadata.

Maps a framework + version to its release date, carries the snapshot date of the
bundled data, and names the current recommended upgrade target per framework.
It also carries two tables published by the AWS Deep Learning Containers
project: the registry account that owns the images in each Region, and the End
of Patch date for each framework version where one is published.

No network: the data is a JSON snapshot shipped inside this package
(``src/eol/data/dlc_available_images.json``) so it travels with the Lambda
(``CodeUri: src/``). The only side effect is reading that bundled file; the
lookups themselves are pure.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

_DEFAULT_DATA_PATH = Path(__file__).parent / "data" / "dlc_available_images.json"


@dataclass(frozen=True)
class Metadata:
    """Resolved DLC release metadata loaded from the bundled snapshot."""

    snapshot_date: date
    source: str
    frameworks: dict[str, Any]
    # Region code -> account that owns the AWS Deep Learning Containers images there.
    registry: dict[str, str] = field(default_factory=dict)
    # Notices the support policy attaches to some images, for example a partial patching limit.
    caveats: tuple[dict[str, Any], ...] = ()

    def registry_status(self, account: str | None, region: str | None) -> str:
        """Whether an image's registry is the AWS Deep Learning Containers registry.

        Returns ``"aws-dlc"``, ``"not-aws-dlc"`` (the Region is known and the
        account differs, so the image is not an AWS container), or
        ``"registry-unverified"`` (no registry is listed for that Region, so it
        cannot be confirmed). Only ``"aws-dlc"`` may receive a verdict.
        """
        owner = self.registry.get(region or "")
        if not owner:
            return "registry-unverified"
        return "aws-dlc" if account == owner else "not-aws-dlc"

    def lookup_published_support(
        self, framework: str | None, version: str | None
    ) -> tuple[date, date] | None:
        """Published ``(GA, EOL)`` dates for a framework version, or ``None``.

        The AWS Deep Learning Containers support policy lists these per minor
        version (for example ``2.6``), so a patch release such as ``2.6.0``
        resolves to its minor line. When a date is published it is the
        authority, ahead of the release date plus 365 days.
        """
        entry = self.frameworks.get(framework or "")
        if not entry or not version:
            return None
        minor = ".".join(version.split(".")[:2])
        row = entry.get("published_support", {}).get(minor)
        if not row:
            return None
        return date.fromisoformat(row["ga"]), date.fromisoformat(row["eol"])

    def support_months(self, framework: str | None) -> int | None:
        """Calendar months of support after release for a framework, or ``None`` for the 365-day estimate.

        The data gives a value only for a framework whose owning team states a window that the
        published policy table does not list (DJL-LMI). A published date always wins over it.
        """
        months = (self.frameworks.get(framework or "") or {}).get("support_months")
        return months if isinstance(months, int) and not isinstance(months, bool) and months > 0 else None
    def lookup_caveat(self, framework: str | None, version: str | None, tag: str | None) -> str | None:
        """The support notice that applies to an image, or ``None``.

        A notice names a framework family, the minor versions it covers, and a word that the image
        tag must contain (for example ``ubuntu``). It does not change the band: the image is still
        inside its published support window, and the notice says what that window does not cover.
        """
        if not (framework and version and tag):
            return None
        minor = ".".join(version.split(".")[:2])
        for caveat in self.caveats:
            if (
                framework.startswith(caveat["framework"])
                and minor in caveat["versions"]
                and caveat["tag_contains"] in tag.lower()
            ):
                return caveat["message"]
        return None

    def lookup_release_date(
        self, framework: str | None, version: str | None, lmi_version: str | None = None
    ) -> date | None:
        """Release date for a framework + version, or ``None`` if unknown.

        For a DJL Large Model Inference (LMI) image, ``lmi_version`` decides:
        the date is that LMI release's, from ``lmi_releases``. An LMI version
        missing from the snapshot returns ``None``; it never falls back to the
        DJL Serving date, because one DJL version carries many LMI releases and
        its date can be later than theirs.

        ``None`` means "not in the snapshot" — the caller treats that as
        unknown/verify, never as supported.
        """
        if not framework:
            return None
        entry = self.frameworks.get(framework)
        if not entry:
            return None
        if lmi_version:
            iso = entry.get("lmi_releases", {}).get(lmi_version)
            return date.fromisoformat(iso) if iso else None
        if not version:
            return None
        iso = entry.get("releases", {}).get(version)
        if not iso:
            return None
        return date.fromisoformat(iso)

    def recommended_target(
        self, framework: str | None, lmi_version: str | None = None
    ) -> str | None:
        """Current recommended upgrade version for a framework, or ``None``.

        For an LMI image the target is the latest LMI tag prefix (for example
        ``0.38.0-lmi30.0.0``) when the snapshot names one.
        """
        if not framework:
            return None
        entry = self.frameworks.get(framework)
        if not entry:
            return None
        if lmi_version and entry.get("latest_supported_lmi"):
            return entry["latest_supported_lmi"]
        return entry.get("latest_supported_version")

    def recommended_images(self, framework: str | None) -> tuple[str | None, list[str]]:
        """Image repository and tags for the recommended version, or ``(None, [])``.

        The tags come from the AWS Deep Learning Containers available images list. One version
        has several tags (CPU and GPU, with and without the SageMaker suffix).
        """
        entry = self.frameworks.get(framework or "")
        if not entry:
            return None, []
        return entry.get("recommended_repository"), list(entry.get("recommended_tags") or [])


def metadata_from_dict(raw: dict[str, Any]) -> Metadata:
    """Build :class:`Metadata` from the parsed data file."""
    return Metadata(
        snapshot_date=date.fromisoformat(raw["snapshot_date"]),
        source=raw.get("source", ""),
        frameworks=raw.get("frameworks", {}),
        registry=raw.get("dlc_registry", {}),
        caveats=tuple(raw.get("caveats") or ()),
    )
def load_raw(path: str | Path | None = None) -> dict[str, Any]:
    """The bundled data file (or an explicit ``path`` for tests), parsed but not validated."""
    data_path = Path(path) if path is not None else _DEFAULT_DATA_PATH
    return json.loads(data_path.read_text(encoding="utf-8"))
def load_metadata(path: str | Path | None = None) -> Metadata:
    """Load the bundled snapshot (or an explicit ``path`` for tests)."""
    return metadata_from_dict(load_raw(path))
