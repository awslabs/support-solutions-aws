# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""A scan request that started nothing gives its lock back: the next click is not told that a scan was just requested."""

import json

import pytest

from api import admin, deps
from tests.unit.workloads.helpers import approver_ctx
from workloads.store import WorkloadStore


class Event(dict):
    def __init__(self, body=None):
        super().__init__(body=json.dumps(body) if body is not None else None)


class LambdaThatFails:
    def invoke(self, **kwargs):
        raise RuntimeError('the scanner function cannot be invoked')


class LambdaThatWorks:
    def __init__(self):
        self.calls = []

    def invoke(self, **kwargs):
        self.calls.append(kwargs)


def test_the_store_gives_a_request_lock_back_and_a_missing_one_is_not_an_error(state_table):
    store = WorkloadStore()
    assert store.acquire_request_lock('web-1b98') is True and store.acquire_request_lock('web-1b98') is False
    store.release_request_lock('web-1b98')
    assert store.acquire_request_lock('web-1b98') is True
    store.release_request_lock('never-held')


@pytest.mark.parametrize('workload', ['', 'all'])
def test_a_failed_invoke_gives_the_lock_back_so_the_next_request_is_not_refused(state_table, monkeypatch, workload):
    monkeypatch.setenv('FLEET_SCANNER_FUNCTION', 'qs-fleet-scanner')
    deps.clear_caches()
    body = {'workload_id': workload} if workload else {}
    monkeypatch.setattr('api.admin.boto3.client', lambda service: LambdaThatFails())

    with pytest.raises(RuntimeError):
        admin.scan_fleet(approver_ctx(), Event(body), {}, None)

    works = LambdaThatWorks()
    monkeypatch.setattr('api.admin.boto3.client', lambda service: works)
    status, answer = admin.scan_fleet(approver_ctx(), Event(body), {}, None)
    assert status == 202 and len(works.calls) == 1

    again = None
    try:
        admin.scan_fleet(approver_ctx(), Event(body), {}, None)
    except Exception as exc:  # noqa: BLE001 - the second request after a started scan is the refusal
        again = exc
    assert getattr(again, 'error', '') == 'scan_already_requested'
