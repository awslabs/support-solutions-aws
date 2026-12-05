# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The scan schedule as the console needs it: an interval in seconds, and when a snapshot counts as stale."""

import os
import re
from typing import Optional

_RATE_RE = re.compile(r'^\s*rate\(\s*(\d+)\s+(minute|minutes|hour|hours|day|days)\s*\)\s*$')
_UNIT_SECONDS = {'minute': 60, 'minutes': 60, 'hour': 3600, 'hours': 3600, 'day': 86400, 'days': 86400}
STALE_GRACE_SECONDS = 600


def interval_seconds(expression: Optional[str] = None) -> Optional[int]:
    """Seconds between scans for `rate(N unit)`; None for a cron expression, a malformed or an empty value.

    Without an argument the FLEET_SCAN_SCHEDULE environment variable is read."""
    if expression is None:
        expression = os.environ.get('FLEET_SCAN_SCHEDULE', '')
    match = _RATE_RE.match(expression or '')
    if not match:
        return None
    seconds = int(match.group(1)) * _UNIT_SECONDS[match.group(2)]
    return seconds or None


def is_stale(age_seconds: float, interval: Optional[int]) -> bool:
    """Older than two scan intervals plus ten minutes. Unknown interval (cron) never reports stale."""
    return interval is not None and age_seconds > 2 * interval + STALE_GRACE_SECONDS
