# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The members of one organization share one external id parameter; a stampede of scan workers reads it once.

The requirement: "1,000 members that share one parameter cost one GetParameter per scan". The scan runs eight worker threads
that all need the parameter at the same moment on the first call; a memo that is checked and filled without a lock lets every
one of them read it (eight reads, not one). The sequential test of the memo cannot see that.
"""

import threading
import time

from botocore.exceptions import ClientError

from accounts.registry import AccountRegistry

PARAMETER = '/multi-account-quota-agent/test/accounts/o-abcde12345/external-id'


class SlowSsm:
    """get_parameter takes long enough for every waiting thread to be inside the call at once."""

    def __init__(self, delay=0.05, fail=False):
        self.reads, self.delay, self.fail, self._lock = 0, delay, fail, threading.Lock()

    def get_parameter(self, Name, WithDecryption):
        with self._lock:
            self.reads += 1
        time.sleep(self.delay)
        if self.fail:
            raise ClientError({'Error': {'Code': 'ParameterNotFound', 'Message': 'x'}}, 'GetParameter')
        return {'Parameter': {'Name': Name, 'Value': 'a-shared-external-id'}}


def stampede(registry, threads=16, param=PARAMETER):
    start, results, errors = threading.Barrier(threads), [], []

    def worker():
        start.wait()
        try:
            results.append(registry.external_id_for_param(param, 'member'))
        except Exception as exc:  # noqa: BLE001 - collected for the assertions
            errors.append(exc)

    pool = [threading.Thread(target=worker) for _ in range(threads)]
    for thread in pool:
        thread.start()
    for thread in pool:
        thread.join()
    return results, errors


def test_sixteen_threads_asking_at_once_cost_one_read():
    ssm = SlowSsm()
    registry = AccountRegistry(table_name='qs-state', ssm_client=ssm)

    results, errors = stampede(registry)

    assert not errors and results == ['a-shared-external-id'] * 16
    assert ssm.reads == 1


class RendezvousSsm:
    """get_parameter returns only when every expected read is inside the call at the same moment, so that the test needs no
    clock: reads that wait for each other never meet, the barrier gives up and the reads fail."""

    def __init__(self, readers, patience=5.0):
        self.barrier = threading.Barrier(readers, timeout=patience)
        self.reads, self._lock = 0, threading.Lock()

    def get_parameter(self, Name, WithDecryption):
        with self._lock:
            self.reads += 1
        self.barrier.wait()
        return {'Parameter': {'Name': Name, 'Value': 'an-external-id'}}


def test_two_parameters_do_not_wait_for_each_other():
    ssm = RendezvousSsm(readers=3)
    registry = AccountRegistry(table_name='qs-state', ssm_client=ssm)
    failures = []

    def read(name):
        try:
            registry.external_id_for_param(name)
        except Exception as exc:  # noqa: BLE001 - a read that never met the others
            failures.append(type(exc).__name__)

    pool = [threading.Thread(target=read, args=(f'/multi-account-quota-agent/test/accounts/{n}/external-id',)) for n in ('a', 'b', 'c')]
    for thread in pool:
        thread.start()
    for thread in pool:
        thread.join()

    assert failures == [] and ssm.reads == 3          # all three were inside get_parameter together


def test_a_failed_read_is_not_remembered_and_every_waiter_sees_a_safe_error():
    ssm = SlowSsm(fail=True)
    registry = AccountRegistry(table_name='qs-state', ssm_client=ssm)

    results, errors = stampede(registry, threads=4)

    assert not results and len(errors) == 4
    assert all('external id for this account is not available' in str(e) for e in errors)
    ssm.fail = False
    assert registry.external_id_for_param(PARAMETER, 'member') == 'a-shared-external-id'


def test_an_invalidated_parameter_is_read_again():
    ssm = SlowSsm(delay=0)
    registry = AccountRegistry(table_name='qs-state', ssm_client=ssm)
    registry.external_id_for_param(PARAMETER)
    registry.external_id_for_param(PARAMETER)
    assert ssm.reads == 1

    registry.invalidate_external_ids(PARAMETER)
    registry.external_id_for_param(PARAMETER)
    assert ssm.reads == 2
