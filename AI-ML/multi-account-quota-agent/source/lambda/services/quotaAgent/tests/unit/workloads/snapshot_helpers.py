# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Builders for snapshot tests: scan results shaped like the scanner's, without any AWS."""

from typing import Dict, Iterable, List, Sequence, Tuple

from fleet.detect import Candidate, ServiceScan
from workloads.models import Workload
from workloads.snapshot import ERROR, OK, SKIPPED_DEADLINE, SKIPPED_UNREACHABLE, UnitError, UnitResult

NOW = 1_760_000_000


def candidate(code: str, utilization: float, service: str = 'ec2', name: str = '', adjustable: bool = True) -> Candidate:
    severity = 'ERROR' if utilization >= 90 else ('WARN' if utilization >= 80 else 'WATCH')
    return Candidate(severity=severity, service_code=service, quota_code=code, quota_name=name or f'Quota {code}',
                     usage=utilization, limit=100.0, utilization=utilization, unit='count',
                     source='service_quotas_usage_metric', adjustable=adjustable)


def scan(*observed: Candidate, inspected: int = 10, trackable: int = 8, measured: int = 6, queries: int = 8) -> ServiceScan:
    return ServiceScan(quotas_inspected=inspected, candidates=[c for c in observed if c.severity != 'WATCH'],
                       observed=list(observed), quotas_with_usage_source=trackable, quotas_measured=measured,
                       metric_queries=queries)


def ok(*observed: Candidate, **sums: int) -> UnitResult:
    return UnitResult(OK, scan=scan(*observed, **sums))


def failed(code: str = 'AccessDenied', kind: str = 'ClientError', access: bool = False) -> UnitResult:
    return UnitResult(ERROR, error=UnitError(code, kind), access_error=access)


DEADLINE = UnitResult(SKIPPED_DEADLINE)
UNREACHABLE = UnitResult(SKIPPED_UNREACHABLE)


def workload(**changes) -> Workload:
    values = dict(workload_id='checkout-ab12', name='Checkout', services=('ec2',), accounts=('*',), regions=(),
                  watch_threshold_pct=60, revision=4, created_at='2026-10-13T08:00:00Z', created_by='sub-alice',
                  updated_at='2026-10-13T08:00:00Z', updated_by='sub-alice')
    values.update(changes)
    return Workload(**values)


def world(targets: Sequence[str], services: Sequence[str] = ('ec2',), region: str = 'us-east-1'
          ) -> Tuple[List[Tuple[str, str, str]], Dict[Tuple[str, str, str], UnitResult]]:
    units = [(key, region, service) for key in targets for service in services]
    return units, {}


def build(w: Workload, units, results, targets, **overrides):
    from workloads.snapshot import build_snapshot
    arguments = dict(scan_id='scan-0001-abcd', scanned_at=NOW, duration_ms=1234, mode='scheduled', admitted=set(),
                     previous=None, now=NOW + 5, interval_seconds=10800)
    arguments.update(overrides)
    return build_snapshot(w, units, results, targets, **arguments)


def rows_of(snapshot) -> List[Tuple[str, str, float]]:
    return [(r['account_id'], r['quota_code'], r['utilization_pct']) for r in snapshot.data['rows']]


def entry_of(snapshot, key: str):
    return next(e for e in snapshot.data['by_account']['rows'] if e[0] == key)


def spread(keys: Iterable[str], per_account: int, utilization: float = 95.0):
    """A result world in which every account has `per_account` rows."""
    keys = list(keys)
    units = [(k, 'us-east-1', 'ec2') for k in keys]
    results = {u: ok(*[candidate(f'L-{i}', utilization - i * 0.01) for i in range(per_account)]) for u in units}
    return keys, units, results
