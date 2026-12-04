# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""CORS headers: Access-Control-Allow-Origin is set only for an Origin on the allow list."""

import pytest

from api.http import cors_headers, response
from context import RequestContext

ORIGIN = 'https://console.example.test'
OTHER = 'https://other.example.test'
ALLOW_ORIGIN = 'Access-Control-Allow-Origin'


def test_an_allow_listed_origin_is_echoed_with_vary(monkeypatch):
    monkeypatch.setenv('CORS_ALLOWED_ORIGINS', f'{ORIGIN},{OTHER}')

    headers = cors_headers(OTHER)

    assert headers[ALLOW_ORIGIN] == OTHER
    assert headers['Vary'] == 'Origin'
    assert headers['Access-Control-Expose-Headers'] == 'X-Correlation-Id'


def test_an_origin_that_is_not_allow_listed_gets_no_allow_origin_header(monkeypatch):
    monkeypatch.setenv('CORS_ALLOWED_ORIGINS', f'{ORIGIN},{OTHER}')

    headers = cors_headers('https://evil.example.net')

    assert ALLOW_ORIGIN not in headers
    assert headers['Vary'] == 'Origin'


@pytest.mark.parametrize('lookalike', [ORIGIN + '/', ORIGIN.upper(), ORIGIN + '.evil.test', 'http://console.example.test', 'null'])
def test_only_an_exact_match_counts(monkeypatch, lookalike):
    monkeypatch.setenv('CORS_ALLOWED_ORIGINS', ORIGIN)

    assert ALLOW_ORIGIN not in cors_headers(lookalike)


@pytest.mark.parametrize('missing', [None, ''])
def test_a_request_without_an_origin_gets_no_allow_origin_header(monkeypatch, missing):
    monkeypatch.setenv('CORS_ALLOWED_ORIGINS', ORIGIN)

    headers = cors_headers(missing)

    assert ALLOW_ORIGIN not in headers
    assert headers['Vary'] == 'Origin'


@pytest.mark.parametrize('configured', ['', ' , ', '*'])
def test_an_empty_or_wildcard_configuration_allows_no_origin(monkeypatch, configured):
    monkeypatch.setenv('CORS_ALLOWED_ORIGINS', configured)

    assert ALLOW_ORIGIN not in cors_headers(ORIGIN)


def test_an_unset_configuration_allows_no_origin(monkeypatch):
    monkeypatch.delenv('CORS_ALLOWED_ORIGINS', raising=False)

    assert ALLOW_ORIGIN not in cors_headers(ORIGIN)


def test_a_wildcard_next_to_a_real_origin_leaves_only_the_real_origin(monkeypatch):
    monkeypatch.setenv('CORS_ALLOWED_ORIGINS', f'*,{ORIGIN}')

    assert cors_headers(ORIGIN)[ALLOW_ORIGIN] == ORIGIN
    assert ALLOW_ORIGIN not in cors_headers(OTHER)


def test_a_response_to_an_unlisted_origin_keeps_the_trace_id_and_omits_allow_origin(monkeypatch):
    monkeypatch.setenv('CORS_ALLOWED_ORIGINS', ORIGIN)
    ctx = RequestContext.system('req-1')

    result = response(200, {'status': 'healthy'}, ctx, 'https://evil.example.net')

    assert result['headers']['X-Correlation-Id'] == ctx.correlation_id
    assert ALLOW_ORIGIN not in result['headers']
