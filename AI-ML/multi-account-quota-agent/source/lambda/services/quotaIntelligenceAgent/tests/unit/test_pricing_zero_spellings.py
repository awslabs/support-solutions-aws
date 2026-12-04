# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Every spelling of zero in a price parameter reaches the code as text and means: no price.

CloudFormation recognizes only 0, 0.0 and 0.00 as the unset price of the default model (the template then supplies the built-in
list price). A longer spelling such as 0.000 is kept as entered, and the code reads it as no price, so the default model has no
cost estimate in that case; the parameter description tells the customer to enter exactly 0.
"""

import pytest

from pricing import cost_basis, estimate_cost_usd

MODEL = 'global.anthropic.claude-sonnet-4-6'


@pytest.mark.parametrize('spelling', ['0', '0.0', '0.00', '0.000', '00', '0.0000'])
def test_a_zero_price_in_any_spelling_means_no_price(monkeypatch, spelling):
    monkeypatch.setenv('MODEL_ID', MODEL)
    monkeypatch.setenv('MODEL_INPUT_USD_PER_MILLION', spelling)
    monkeypatch.setenv('MODEL_OUTPUT_USD_PER_MILLION', spelling)

    assert estimate_cost_usd(MODEL, 1_000_000, 1_000_000) is None
    assert cost_basis(MODEL) == 'price_not_set'
