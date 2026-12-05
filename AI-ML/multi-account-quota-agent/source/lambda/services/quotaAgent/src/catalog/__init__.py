# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Service catalog: which AWS services Multi-Account Quota Agent scans by default and how they are presented."""

import json
import os
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, List, Tuple

_CATALOG_PATH = Path(__file__).with_name('services.json')
_FALLBACK_REGION = 'us-east-1'
_REQUIRED_FIELDS = ('code', 'name', 'category', 'default', 'notes')


class CatalogError(ValueError):
    """The catalog file is malformed."""


@lru_cache(maxsize=1)
def _load() -> Tuple[Dict[str, Any], ...]:
    with _CATALOG_PATH.open(encoding='utf-8') as handle:
        document = json.load(handle)
    entries = document.get('services')
    if not isinstance(entries, list) or not entries:
        raise CatalogError('services.json must contain a non-empty "services" list')

    seen = set()
    for entry in entries:
        missing = [field for field in _REQUIRED_FIELDS if field not in entry]
        if missing:
            raise CatalogError(f'catalog entry {entry.get("code", "?")!r} is missing {missing}')
        if entry['code'] in seen:
            raise CatalogError(f'duplicate service code {entry["code"]!r}')
        seen.add(entry['code'])
    return tuple(entries)


def load_catalog() -> List[Dict[str, Any]]:
    """All catalog entries as fresh dicts (callers may mutate the result)."""
    return [dict(entry) for entry in _load()]


def default_service_codes() -> List[str]:
    """Service codes scanned when the caller does not choose any."""
    return [entry['code'] for entry in _load() if entry['default']]


def service_name(code: str) -> str:
    """Display name for a service code; unknown codes are returned unchanged."""
    for entry in _load():
        if entry['code'] == code:
            return entry['name']
    return code


def default_regions() -> List[str]:
    """Regions scanned by default: SCAN_REGIONS (comma list), else the deployment region."""
    configured = [r.strip() for r in os.environ.get('SCAN_REGIONS', '').split(',') if r.strip()]
    if configured:
        return configured
    return [os.environ.get('DEFAULT_REGION') or os.environ.get('AWS_REGION') or _FALLBACK_REGION]
