# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Tolerant number parsing for values that arrive as floats, Decimals or strings."""

from decimal import Decimal
from typing import Any, Optional


def to_float(value: Any) -> Optional[float]:
    """Numbers as the APIs and tables really deliver them: float, int, Decimal, '85.5' or '85.5%'.

    A percent string is returned as the number before the sign (85.5), not as a fraction.
    Returns None when the value is missing or not finite, so callers must handle unknown.
    """
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, str):
        text = value.strip().rstrip('%').replace(',', '').strip()
        try:
            number = float(text)
        except ValueError:
            return None
    elif isinstance(value, (int, float, Decimal)):
        number = float(value)
    else:
        return None
    return number if number == number and number not in (float('inf'), float('-inf')) else None
