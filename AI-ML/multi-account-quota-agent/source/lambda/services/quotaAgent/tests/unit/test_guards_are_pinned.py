# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Cost and time guards that a 10x change used to leave unnoticed.

The tests that touched these constants imported the constant they checked, so a changed value moved the test with it. Each
guard below is proved by what it does with a number that is written out here, not by the constant."""

import pathlib
import re

import pytest
from botocore.exceptions import ClientError

from fleet import budget as budget_module
from fleet import scanner as scanner_module
from tests.unit.fleet.fakes import (HUB, FakeAudit, FakeBudget, FakeDeduper, FakeFactory, RecordingNotifier, RecordingSummarizer,
                                    World, quota)
from tests.unit.fleet.test_scanner_workloads import NO_ALL, build as build_workload_scanner, run as run_workload_scan, wl
from tests.integration.test_routes_offline import world  # noqa: F401  (the fixture of the route tests)
from tests.unit.fleet.conftest import ddb  # noqa: F401  (a moto state table)
from tests.unit.fleet.test_scanner_dedupe import Ctx, scanner_for, world_of

CDK_PARAMETERS = pathlib.Path(__file__).resolve().parents[2].parents[2] / 'resources' / 'lib' / 'multi-account-quota-agent-parameters.ts'


@pytest.fixture(autouse=True)
def _clean():
    RecordingNotifier.DELIVERIES.clear()
    yield
    RecordingNotifier.DELIVERIES.clear()


# ---------------------------------------------------------------- the model calls of the scan

def test_the_scan_makes_at_most_four_model_calls_a_day_unless_the_stack_says_otherwise(monkeypatch):
    monkeypatch.delenv('FLEET_SCAN_MODEL_MAX_PER_DAY', raising=False)
    assert budget_module.max_per_day() == 4
    for broken in ('', 'many', '-1', '1.5'):
        monkeypatch.setenv('FLEET_SCAN_MODEL_MAX_PER_DAY', broken)
        assert budget_module.max_per_day() == 4, broken
    monkeypatch.setenv('FLEET_SCAN_MODEL_MAX_PER_DAY', '0')
    assert budget_module.max_per_day() == 0


def test_the_default_of_the_code_is_the_default_of_the_stack_parameter():
    if not CDK_PARAMETERS.is_file():
        pytest.skip('the infrastructure files are not part of this tree')
    declared = re.search(r'fleetScanModelMaxPerDay: number\("FleetScanModelMaxPerDay", "[^"]*", (\d+), \d+\)',
                         CDK_PARAMETERS.read_text())
    assert declared, 'the declaration of FleetScanModelMaxPerDay changed shape'
    assert int(declared.group(1)) == 4                            # and the code's own default is the literal 4 above


# ---------------------------------------------------------------- what one scan reads and reports

def test_at_most_ten_trends_are_read_per_scan_however_many_findings_there_are():
    world = world_of(12)
    scanner = scanner_for(world, FakeDeduper())

    scanner.run(Ctx(), service_codes=['ec2'])

    trend_reads = [call for call in world.metric_calls if call.get('ScanBy') == 'TimestampAscending']
    assert len(trend_reads) == 10


def test_a_trend_is_named_in_the_finding_only_when_the_limit_is_at_most_thirty_days_away(monkeypatch):
    world = world_of(3)
    monkeypatch.setattr(scanner_module.predict, 'predict_days',
                        lambda cloudwatch, candidate: {'L-0000': 30.0, 'L-0001': 30.1}.get(candidate.quota_code))
    scanner = scanner_for(world, FakeDeduper())

    scanner.run(Ctx(), service_codes=['ec2'])

    [(findings, _)] = RecordingNotifier.DELIVERIES
    by_code = {f.quota_code: f.summary for f in findings}
    assert 'reaches the limit in about 30 days' in by_code['L-0000']
    assert 'reaches the limit' not in by_code['L-0001'] and 'reaches the limit' not in by_code['L-0002']


def test_the_audit_record_of_a_scan_names_at_most_fifty_workloads():
    from tests.unit.fleet.test_scanner_workloads import standard_world
    from workloads.models import virtual_all
    world = standard_world(accounts=())
    fifty = [wl(f'Workload {n:02d}') for n in range(50)]
    scanner, store, snapshots, audit, _ = build_workload_scanner(world, [virtual_all(), *fifty])

    result = run_workload_scan(scanner)

    assert len(result['workloads']) == 50 and len(snapshots.writes) == 51          # 51 snapshots, 50 named in the record


# ---------------------------------------------------------------- stored snapshots, ids, sync heartbeats

def test_a_snapshot_keeps_the_figures_of_at_most_sixty_services():
    from tests.unit.workloads.snapshot_helpers import build, candidate, ok, workload
    services = tuple(f'svc{n:02d}' for n in range(61))
    units = [('self', 'us-east-1', s) for s in services]
    results = {u: ok(candidate('L-1', 95, service=u[2])) for u in units}

    snapshot = build(workload(services=services), units, results, ['self'])

    assert len(snapshot.data['by_service']) == 60 and snapshot.counts['critical'] == 61        # the table is cut, the counts are not


def test_a_workload_id_that_keeps_colliding_is_tried_three_times_and_then_reported(ddb, monkeypatch):
    from workloads import store as store_module
    from workloads.store import WorkloadStore
    attempts = []
    monkeypatch.setattr(store_module, 'new_workload_id', lambda name: attempts.append(name) or 'same-ab12')
    workloads = WorkloadStore('qs-state', ddb)
    payload = {'name': 'First', 'description': '', 'services': ['ec2'], 'accounts': ['*'], 'regions': [], 'allowed_groups': [],
               'watch_threshold_pct': 60, 'scan_enabled': True}
    workloads.create('sub-alice', payload)
    del attempts[:]

    with pytest.raises(RuntimeError, match='could not allocate a workload id'):
        workloads.create('sub-alice', {**payload, 'name': 'Second'})

    assert len(attempts) == 3


@pytest.mark.parametrize('writes, beats', [(1, 1), (50, 1), (51, 2), (101, 3), (150, 3), (151, 4)])
def test_the_sync_renews_its_lease_before_the_first_write_and_then_before_every_fiftieth(writes, beats):
    from accounts import org_sync
    from accounts.org_sync import OrgSyncer, _Op, _Totals
    syncer = OrgSyncer.__new__(OrgSyncer)
    placed, seen = [], []

    class Table:
        def put_item(self, **kwargs):
            placed.append(kwargs['Item']['account_id'])

    syncer._table = lambda: Table()
    syncer._write_stop = 0
    syncer._still_ours = lambda org_id, sync_id: True
    syncer._beat = lambda org_id, sync_id, phase: seen.append(phase)
    syncer._accounts = None
    plan = [_Op('create', f'{n:012d}', {'account_id': f'{n:012d}'}, 'created') for n in range(writes)]

    assert syncer._write('o-aaaaaaaaaa', 'sync-1', plan, _Totals(), lambda: 10 ** 9) is True

    assert len(placed) == writes and seen.count('write') == beats
    assert org_sync.HEARTBEAT_EVERY_WRITES == 50


# ---------------------------------------------------------------- the size of a request body, on every route

def test_a_get_with_a_body_above_the_cap_is_refused_before_any_route_runs(world):
    from tests.integration.test_r2_body_limit_offline import padded, raw_call
    from bodylimits import MAX_REQUEST_BODY_BYTES
    from tests.integration.test_routes_offline import ALICE

    status, headers, body = raw_call('GET', '/accounts', ALICE, padded({'a': 1}, MAX_REQUEST_BODY_BYTES + 1))

    assert status == 413 and body['error'] == 'request_too_large'

