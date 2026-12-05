# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Prices come from the configuration; a model without one is unpriced, never priced as another model."""

import pytest

from pricing import CACHE_READ_RATIO, CACHE_WRITE_RATIO, Rates, cost_basis, estimate_cost_usd, rates_for

MODEL = 'global.anthropic.claude-sonnet-4-6'


@pytest.fixture
def priced(monkeypatch):
    monkeypatch.setenv('MODEL_ID', MODEL)
    monkeypatch.setenv('MODEL_INPUT_USD_PER_MILLION', '3.3')
    monkeypatch.setenv('MODEL_OUTPUT_USD_PER_MILLION', '16.5')


def test_configured_prices_reproduce_the_known_total(priced):
    # 3.30 + 16.50 per million input and output tokens is 19.80 for a million of each.
    assert estimate_cost_usd(MODEL, 1_000_000, 1_000_000) == pytest.approx(19.8)


def test_cache_tokens_use_the_claude_ratios(priced):
    assert (CACHE_READ_RATIO, CACHE_WRITE_RATIO) == (0.1, 1.25)
    cost = estimate_cost_usd(MODEL, 0, 0, cache_read=1_000_000, cache_write=1_000_000)
    assert cost == pytest.approx(0.33 + 4.125)
    assert rates_for(MODEL) == Rates(input=3.3, output=16.5, cache_read=pytest.approx(0.33), cache_write=pytest.approx(4.125))


def test_the_default_model_price_the_template_supplies_is_used_as_given(monkeypatch):
    monkeypatch.setenv('MODEL_ID', MODEL)
    monkeypatch.setenv('MODEL_INPUT_USD_PER_MILLION', '3')
    monkeypatch.setenv('MODEL_OUTPUT_USD_PER_MILLION', '15')
    assert estimate_cost_usd(MODEL, 1_000_000, 1_000_000) == pytest.approx(18.0)
    assert cost_basis(MODEL) == 'list_price'


def test_an_unknown_id_is_unpriced(priced):
    assert rates_for('some.other.model') is None
    assert estimate_cost_usd('some.other.model', 1000, 1000) is None
    assert cost_basis('some.other.model') == 'price_not_set'
    assert rates_for('') is None


def test_a_distinct_scan_model_id_is_unpriced_even_when_chat_is_priced(priced):
    scan = 'global.anthropic.claude-haiku-4-5-20251001-v1:0'
    assert rates_for(scan) is None
    assert estimate_cost_usd(scan, 8000, 1000) is None


def test_the_chat_id_matches_after_stripping_the_configured_value(monkeypatch):
    monkeypatch.setenv('MODEL_ID', f'  {MODEL}  ')
    monkeypatch.setenv('MODEL_INPUT_USD_PER_MILLION', '1')
    monkeypatch.setenv('MODEL_OUTPUT_USD_PER_MILLION', '2')
    assert rates_for(MODEL) is not None


@pytest.mark.parametrize('price_in, price_out', [
    ('0', '15'), ('3', '0'), ('0', '0'), ('', '15'), ('3', ''), ('-1', '15'), ('3', '-2'), ('abc', '15'),
    ('3', 'nan'), ('inf', '15'), (None, '15'), ('3', None),
])
def test_zero_negative_missing_or_non_numeric_prices_mean_unpriced(monkeypatch, price_in, price_out):
    monkeypatch.setenv('MODEL_ID', MODEL)
    for name, value in (('MODEL_INPUT_USD_PER_MILLION', price_in), ('MODEL_OUTPUT_USD_PER_MILLION', price_out)):
        if value is None:
            monkeypatch.delenv(name, raising=False)
        else:
            monkeypatch.setenv(name, value)
    assert rates_for(MODEL) is None
    assert estimate_cost_usd(MODEL, 1000, 1000) is None
    assert cost_basis(MODEL) == 'price_not_set'


def test_nothing_is_priced_without_a_configured_model(monkeypatch):
    monkeypatch.delenv('MODEL_ID')
    monkeypatch.setenv('MODEL_INPUT_USD_PER_MILLION', '3')
    monkeypatch.setenv('MODEL_OUTPUT_USD_PER_MILLION', '15')
    assert rates_for(MODEL) is None


def test_zero_usage_costs_nothing(priced):
    assert estimate_cost_usd(MODEL, 0, 0) == 0.0


def test_there_is_no_built_in_price_table():
    import pricing
    for name in ('_FAMILY_RATES', '_SONNET', '_HAIKU', 'PRICES_FETCHED_ON'):
        assert not hasattr(pricing, name)
