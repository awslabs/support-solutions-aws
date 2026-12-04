# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Check typed service codes against the codes Service Quotas lists for the hub account.

A well-formed code that Service Quotas does not list is still saved; the caller only gets a warning. Any failure to ask
gives no warning at all."""

import logging
import threading
import time
from typing import Any, Callable, Dict, FrozenSet, List, Optional, Sequence

from catalog import load_catalog

logger = logging.getLogger(__name__)

CACHE_SECONDS = 3600
_lock = threading.Lock()
_cache: Dict[str, Any] = {'expires': 0.0, 'codes': None}


def clear_cache() -> None:
    with _lock:
        _cache.update(expires=0.0, codes=None)


def _listed_codes(factory: Any, clock: Callable[[], float]) -> Optional[FrozenSet[str]]:
    with _lock:
        if _cache['codes'] is not None and _cache['expires'] > clock():
            return _cache['codes']
    try:
        paginator = factory.client('service-quotas').get_paginator('list_services')
        codes = frozenset(service['ServiceCode'] for page in paginator.paginate()
                          for service in page.get('Services', []))
    except Exception as exc:  # noqa: BLE001 - a failed check is no warning, never an error
        logger.warning('could not list Service Quotas services: %s', type(exc).__name__)
        return None
    with _lock:
        _cache.update(expires=clock() + CACHE_SECONDS, codes=codes)
    return codes


def unknown_codes(codes: Sequence[str], factory: Any, *, clock: Callable[[], float] = time.monotonic
                  ) -> Optional[List[str]]:
    """Codes that are neither in the catalog nor listed by Service Quotas; None when the list could not be read.

    Catalog codes need no call. The listing is cached for an hour per process."""
    known = {entry['code'] for entry in load_catalog()}
    candidates = [code for code in dict.fromkeys(codes) if code not in known]
    if not candidates:
        return []
    listed = _listed_codes(factory, clock)
    if listed is None:
        return None
    return [code for code in candidates if code not in listed]
