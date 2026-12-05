# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The scan interval, the stale rule and the service-code check."""

import pytest

from workloads import schedule, services


@pytest.mark.parametrize('expression, seconds', [
    ('rate(3 hours)', 10800), ('rate(1 hour)', 3600), ('rate(1 day)', 86400), ('rate(2 days)', 172800),
    ('rate(5 minutes)', 300), ('rate(1 minute)', 60), (' rate( 12  hours ) ', 43200)])
def test_rate_expressions_give_an_interval(expression, seconds):
    assert schedule.interval_seconds(expression) == seconds


@pytest.mark.parametrize('expression', ['cron(0 */3 * * ? *)', '', 'rate(0 hours)', 'rate(x hours)', 'rate(3 weeks)',
                                        'rate(3)', 'every 3 hours', 'rate(-3 hours)', None])
def test_anything_else_has_no_interval(expression, monkeypatch):
    monkeypatch.delenv('FLEET_SCAN_SCHEDULE', raising=False)
    assert schedule.interval_seconds(expression) is None


def test_the_environment_is_the_default_source(monkeypatch):
    monkeypatch.setenv('FLEET_SCAN_SCHEDULE', 'rate(3 hours)')
    assert schedule.interval_seconds() == 10800
    assert schedule.interval_seconds('rate(1 hour)') == 3600
    monkeypatch.setenv('FLEET_SCAN_SCHEDULE', 'cron(0 12 * * ? *)')
    assert schedule.interval_seconds() is None


def test_stale_means_older_than_two_intervals_plus_ten_minutes():
    interval = 10800
    limit = 2 * interval + 600
    assert not schedule.is_stale(limit, interval) and schedule.is_stale(limit + 1, interval)
    assert not schedule.is_stale(0, interval)
    assert not schedule.is_stale(10 ** 9, None)


class RecordingFactory:
    def __init__(self, listed=('ec2', 'medialive'), error=None):
        self.listed, self.error, self.calls = list(listed), error, 0

    def client(self, service, **kwargs):
        assert service == 'service-quotas' and not kwargs
        self.calls += 1
        if self.error:
            raise self.error
        factory = self

        class Paginator:
            @staticmethod
            def paginate():
                return iter([{'Services': [{'ServiceCode': code} for code in factory.listed[:1]]},
                             {'Services': [{'ServiceCode': code} for code in factory.listed[1:]]}])

        class Client:
            @staticmethod
            def get_paginator(name):
                assert name == 'list_services'
                return Paginator()

        return Client()


@pytest.fixture(autouse=True)
def _clean_cache():
    services.clear_cache()
    yield
    services.clear_cache()


def test_catalog_codes_need_no_call():
    factory = RecordingFactory(error=RuntimeError('must not be called'))
    assert services.unknown_codes(['ec2', 'lambda', 'dynamodb'], factory) == []
    assert factory.calls == 0


def test_a_code_that_service_quotas_does_not_list_is_reported_and_a_listed_one_is_not():
    factory = RecordingFactory()
    assert services.unknown_codes(['ec2', 'medialive', 'nosuchservice', 'nosuchservice'], factory) == ['nosuchservice']


def test_the_listing_is_cached_for_an_hour_per_process():
    clock = [1000.0]
    factory = RecordingFactory()
    assert services.unknown_codes(['x1'], factory, clock=lambda: clock[0]) == ['x1']
    assert services.unknown_codes(['x2'], factory, clock=lambda: clock[0]) == ['x2']
    assert factory.calls == 1
    clock[0] += services.CACHE_SECONDS + 1
    services.unknown_codes(['x3'], factory, clock=lambda: clock[0])
    assert factory.calls == 2
    services.clear_cache()
    services.unknown_codes(['x4'], factory, clock=lambda: clock[0])
    assert factory.calls == 3


def test_any_exception_gives_no_answer_and_is_not_cached():
    broken = RecordingFactory(error=PermissionError('denied'))
    assert services.unknown_codes(['nosuchservice'], broken) is None
    healthy = RecordingFactory()
    assert services.unknown_codes(['nosuchservice'], healthy) == ['nosuchservice']
