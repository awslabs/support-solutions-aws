# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""List-price estimates for Amazon Bedrock model usage, from the prices the operator configured.

There is no price table here. The stack parameters InputUsdPerMillion and OutputUsdPerMillion reach the code as
MODEL_INPUT_USD_PER_MILLION and MODEL_OUTPUT_USD_PER_MILLION; the template supplies the list price of the default model
for those two values only when ModelId is the default and the parameters are left at 0, and 0 means "not priced". Only the
chat model (MODEL_ID) has a price: any other id, the scan model included, and any model whose price is missing, zero,
negative or not a number is unpriced, and the estimate is None. A model is never priced as another model.

Cache read is 0.1 and cache write 1.25 times the input price (the ratios Anthropic publishes for prompt caching). These
are list prices for an estimate shown to the user, not a bill: discounts, guardrail charges and provisioned throughput are
not included.
"""

import math
import os
from typing import NamedTuple, Optional

CACHE_READ_RATIO = 0.1
CACHE_WRITE_RATIO = 1.25
_PER_TOKEN = 1_000_000


class Rates(NamedTuple):
    input: float
    output: float
    cache_read: float
    cache_write: float


def _price(raw: Optional[str]) -> Optional[float]:
    try:
        value = float(raw or '')
    except (TypeError, ValueError):
        return None
    return value if math.isfinite(value) and value > 0 else None


def rates_for(model_id: str) -> Optional[Rates]:
    """USD per million tokens for the model, or None when it has no configured price."""
    configured = os.environ.get('MODEL_ID', '').strip()
    if not model_id or model_id != configured:
        return None
    price_in = _price(os.environ.get('MODEL_INPUT_USD_PER_MILLION'))
    price_out = _price(os.environ.get('MODEL_OUTPUT_USD_PER_MILLION'))
    if price_in is None or price_out is None:
        return None
    return Rates(input=price_in, output=price_out, cache_read=price_in * CACHE_READ_RATIO,
                 cache_write=price_in * CACHE_WRITE_RATIO)


def estimate_cost_usd(model_id: str, input_tokens: int, output_tokens: int,
                      cache_read: int = 0, cache_write: int = 0) -> Optional[float]:
    """List-price estimate in USD for one request, rounded to 6 decimals; None when the model is unpriced.

    Bedrock reports cache read and write tokens separately from input tokens, so all four counts are additive.
    """
    rates = rates_for(model_id)
    if rates is None:
        return None
    total = (input_tokens * rates.input
             + output_tokens * rates.output
             + cache_read * rates.cache_read
             + cache_write * rates.cache_write) / _PER_TOKEN
    return round(total, 6)


def cost_basis(model_id: str) -> str:
    """'list_price' when the estimate uses configured prices, otherwise 'price_not_set'."""
    return 'list_price' if rates_for(model_id) is not None else 'price_not_set'
