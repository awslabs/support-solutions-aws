# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Workloads: saved scopes of services, accounts and Regions with their own dashboards."""

import functools
from typing import Any


@functools.lru_cache(maxsize=None)
def workload_store() -> Any:
    """The process-wide WorkloadStore (STATE_TABLE); api.deps.workload_store delegates here."""
    from workloads.store import WorkloadStore
    return WorkloadStore()


@functools.lru_cache(maxsize=None)
def snapshot_store() -> Any:
    """The process-wide SnapshotStore (STATE_TABLE); api.deps.snapshot_store delegates here."""
    from workloads.snapshot import SnapshotStore
    return SnapshotStore()


def clear_caches() -> None:
    """Drop the cached stores and the service-code listing. Used by tests and by api.deps.clear_caches."""
    for accessor in (workload_store, snapshot_store):
        clear = getattr(accessor, 'cache_clear', None)      # a test may have replaced the accessor with a plain function
        if clear is not None:
            clear()
    from workloads import services
    services.clear_cache()
