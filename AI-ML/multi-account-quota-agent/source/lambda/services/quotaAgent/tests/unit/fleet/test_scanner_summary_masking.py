# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The summary of a scan is masked before it reaches the notifier plug-ins, whether the model wrote it or not."""

import pytest

from src.fleet.scanner import FleetScanner
from src.plugins import PluginRegistry
from tests.unit.fleet.fakes import (HUB, FakeAudit, FakeBudget, FakeDeduper, FakeFactory, RecordingNotifier,
                                    RecordingSummarizer, World, quota)

ACCESS_KEY = 'AKIAIOSFODNN7EXAMPLE'  # pragma: allowlist secret  # gitleaks:allow
SECRET_KEY = 'wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY'  # pragma: allowlist secret  # nosec B105 - AWS documentation example key  # gitleaks:allow
DIRTY = (f'Rotate key {ACCESS_KEY} with secret_access_key={SECRET_KEY} used by '
         f'arn:aws:iam::{HUB}:role/Admin in account {HUB}.')
MASKED = ('Rotate key [ACCESS_KEY_REDACTED] with secret_access_key=[SECRET_REDACTED] used by '
          f'arn:aws:iam::[ACCOUNT_ID]:role/Admin in account {HUB}.')   # a bare account id stays, as in the chat answer
NOTIFIER = 'module:tests.unit.fleet.fakes:RecordingNotifier'


class Ctx:
    correlation_id = 'corr-0001-mask'


@pytest.fixture(autouse=True)
def _clean_deliveries():
    RecordingNotifier.DELIVERIES.clear()
    yield
    RecordingNotifier.DELIVERIES.clear()


def scan(summarizer, budget):
    world = World()
    world.quotas[('', 'us-east-1', 'ec2')] = [quota('L-WARN', name='Running On-Demand vCPUs', metric='m-warn')]
    world.current.update({'m-warn': [85.0]})
    scanner = FleetScanner(
        factory=FakeFactory(world), registry=PluginRegistry.from_config([{'id': NOTIFIER}]), deduper=FakeDeduper(),
        audit=FakeAudit(), budget=budget, summarizer_factory=lambda: summarizer, hub_account_id=HUB)
    return scanner.run(Ctx(), service_codes=['ec2'])


def test_a_model_summary_reaches_the_notifiers_masked():
    result = scan(RecordingSummarizer(DIRTY), FakeBudget([True]))

    assert result['model_called'] and result['notifications'][0]['delivered']
    [(_, summary)] = RecordingNotifier.DELIVERIES
    assert summary == MASKED
    assert ACCESS_KEY not in summary and SECRET_KEY not in summary


def test_the_plain_summary_keeps_the_account_id_of_the_finding():
    """No model call: the deterministic text names the account, and the account id stays readable."""
    scan(RecordingSummarizer(DIRTY), FakeBudget([False]))

    [(_, summary)] = RecordingNotifier.DELIVERIES
    assert f'(account {HUB})' in summary and 'REDACTED' not in summary
