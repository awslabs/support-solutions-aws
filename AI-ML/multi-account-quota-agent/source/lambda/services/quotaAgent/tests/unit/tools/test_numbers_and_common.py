# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Parsing helpers and the shared fan-out helper."""

import contextvars
import threading
import time
from decimal import Decimal

import pytest

from tools._common import dumps, run_parallel, severity, to_float, valid_codes


class TestToFloat:
    @pytest.mark.parametrize('value,expected', [
        (5, 5.0), (2.5, 2.5), (Decimal('85.5'), 85.5), ('85.5%', 85.5), ('100%', 100.0), (' 1,234.5 ', 1234.5),
        ('7', 7.0), (Decimal('0'), 0.0),
    ])
    def test_parses_what_the_apis_and_tables_deliver(self, value, expected):
        assert to_float(value) == expected

    @pytest.mark.parametrize('value', [None, '', '%', 'abc', True, float('nan'), float('inf'), Decimal('NaN'), [], {}])
    def test_unknown_is_none_never_a_guess(self, value):
        assert to_float(value) is None

    def test_decimal_arithmetic_with_floats_works_after_parsing(self):
        assert to_float(Decimal('10')) / 4.0 == 2.5


def test_severity_bands():
    assert [severity(p) for p in (50, 79.9, 80, 89.9, 90, 150)] == ['WATCH', 'WATCH', 'WARN', 'WARN', 'ERROR', 'ERROR']


def test_dumps_is_compact():
    assert dumps({'a': [1, 2], 'b': Decimal('1.5')}) == '{"a":[1,2],"b":"1.5"}'


@pytest.mark.parametrize('service,quota', [('ec2', 'L-1216C47A'), ('', ''), ('lambda', '')])
def test_valid_codes_accepts_real_codes(service, quota):
    assert valid_codes(service, quota) is None


@pytest.mark.parametrize('service,quota', [('ec2;drop', ''), ('ec2\n', ''), ('', 'L-1 2'), ('x' * 65, ''), ('ec2', '../x')])
def test_valid_codes_rejects_model_supplied_garbage(service, quota):
    assert 'invalid_' in valid_codes(service, quota)


class TestRunParallel:
    def test_results_keep_input_order_and_errors_are_isolated(self):
        def work(n):
            if n == 2:
                raise ValueError('bad')
            return n * 10

        results = run_parallel(work, [1, 2, 3])
        assert [(i, v) for i, v, _ in results] == [(1, 10), (2, None), (3, 30)]
        assert isinstance(results[1][2], ValueError)

    def test_deadline_reports_unfinished_work_as_timeout(self):
        release, finished = threading.Event(), []

        def blocked(n):
            release.wait(10)
            finished.append(n)
            return n

        try:
            results = run_parallel(blocked, [1, 2], max_workers=2, deadline=time.monotonic() + 0.2)
            assert finished == []                  # the call came back while both units were still blocked: no clock bound
        finally:
            release.set()
        assert all(isinstance(error, TimeoutError) for _, _, error in results)

    def test_workers_see_the_callers_context_variables(self):
        var = contextvars.ContextVar('v', default='unset')
        var.set('request-1')
        assert [v for _, v, _ in run_parallel(lambda _: var.get(), range(5))] == ['request-1'] * 5

    def test_empty_input(self):
        assert run_parallel(lambda x: x, []) == []
