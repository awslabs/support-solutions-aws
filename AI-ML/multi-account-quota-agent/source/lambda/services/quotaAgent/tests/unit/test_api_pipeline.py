# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""POST /pipeline route: wall-clock budget, request validation and per-user cap."""

import json
from types import SimpleNamespace

import pytest

import api.pipeline as pipeline_api
from api import deps
from api.http import ApiError
from limits import LimitExceeded
from pipeline.orchestrator import SAFETY_MARGIN_MS


class LambdaContext:
    def __init__(self, remaining_ms=300_000):
        self.remaining_ms = remaining_ms

    def get_remaining_time_in_millis(self):
        return self.remaining_ms


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def make_ctx():
    actor = SimpleNamespace(sub='sub-1', username='alice', email='alice@example.test', groups=())
    return SimpleNamespace(actor=actor, region='us-east-1', correlation_id='corr-0001-aaaa', session_id='s')


def event(body):
    return {'body': json.dumps(body), 'headers': {}}


class FakeLimiter:
    def __init__(self, exceeded=None):
        self.started = []
        self.exceeded = exceeded

    def start_request(self, sub):
        if self.exceeded:
            raise self.exceeded
        self.started.append(sub)


@pytest.fixture(autouse=True)
def limiter(monkeypatch):
    fake = FakeLimiter()
    monkeypatch.setattr(deps, 'limiter', lambda: fake)
    monkeypatch.setattr(pipeline_api, 'audit', lambda *a, **k: None)
    monkeypatch.setattr('api.common.audit', lambda *a, **k: None)
    return fake


@pytest.fixture
def clock(monkeypatch):
    c = Clock()
    monkeypatch.setattr(pipeline_api.time, 'monotonic', c)
    return c


class TestApiBudget:
    def test_budget_expires_inside_the_gateway_window_even_with_a_long_lambda_timeout(self, clock):
        remaining = pipeline_api.api_budget_remaining_ms(LambdaContext(300_000), started=clock.now)
        assert remaining() >= SAFETY_MARGIN_MS                      # fresh: plenty of working time
        clock.now += 23.9
        assert remaining() >= SAFETY_MARGIN_MS                      # still inside the 24 s budget
        clock.now += 0.2
        assert remaining() < SAFETY_MARGIN_MS                       # run_pipeline's out_of_time() is now true

    def test_the_lambda_clock_wins_when_it_is_shorter(self, clock):
        remaining = pipeline_api.api_budget_remaining_ms(LambdaContext(7_000), started=clock.now)
        assert remaining() == 7_000

    def test_works_without_a_lambda_clock(self, clock):
        remaining = pipeline_api.api_budget_remaining_ms(object(), started=clock.now)
        assert remaining() > SAFETY_MARGIN_MS

    def test_start_hands_run_pipeline_the_api_budget(self, clock, monkeypatch):
        seen = {}

        def fake_run(pipeline_id, config, remaining_ms_fn=None, **kwargs):
            seen['fn'] = remaining_ms_fn
            return {'pipeline_id': pipeline_id, 'status': 'complete'}

        monkeypatch.setattr(pipeline_api, 'run_pipeline', fake_run)
        status, body = pipeline_api.start(make_ctx(), event({}), {}, LambdaContext())
        assert status == 200 and body['status'] == 'complete'
        assert seen['fn']() >= SAFETY_MARGIN_MS
        clock.now += 25
        assert seen['fn']() < SAFETY_MARGIN_MS


class TestRequestValidationAndCap:
    @pytest.fixture
    def captured(self, monkeypatch):
        seen = {}

        def fake_run(pipeline_id, config, remaining_ms_fn=None, **kwargs):
            seen['config'] = config
            return {'pipeline_id': pipeline_id, 'status': 'complete'}

        monkeypatch.setattr(pipeline_api, 'run_pipeline', fake_run)
        return seen

    def call(self, body):
        return pipeline_api.start(make_ctx(), event(body), {}, LambdaContext())

    def test_a_pipeline_run_counts_against_the_daily_cap(self, limiter, captured):
        self.call({})
        assert limiter.started == ['sub-1']

    def test_a_reached_cap_returns_429_before_any_scan(self, limiter, captured):
        limiter.exceeded = LimitExceeded(300, 300, '2026-10-10T00:00:00+00:00')
        with pytest.raises(ApiError) as exc:
            self.call({})
        assert exc.value.status == 429 and 'config' not in captured

    def test_duplicate_services_are_collapsed_in_order(self, captured):
        self.call({'services': ['ec2', 'lambda', 'ec2', 'ec2 ']})
        assert captured['config']['services'] == ['ec2', 'lambda']

    def test_more_than_the_maximum_distinct_services_is_refused(self, limiter, captured):
        with pytest.raises(ApiError) as exc:
            self.call({'services': [f'svc{i}' for i in range(pipeline_api.MAX_SERVICES + 1)]})
        assert exc.value.status == 400 and 'config' not in captured

    def test_thousands_of_repeats_of_one_code_are_cheap(self, captured):
        self.call({'services': ['ec2'] * 1000})
        assert captured['config']['services'] == ['ec2']

    @pytest.mark.parametrize('services', ['ec2', [1], ['ec2; drop'], [''], ['x' * 65]])
    def test_malformed_services_are_refused(self, captured, services):
        with pytest.raises(ApiError) as exc:
            self.call({'services': services})
        assert exc.value.status == 400
