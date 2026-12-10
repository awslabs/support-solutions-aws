# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Scheduled entry point that refreshes the End of Life (EOL) data in the private data bucket.

A run that cannot store valid data raises, so the function's error alarm fires and the collector keeps
using the data it has.
"""
from __future__ import annotations

import logging
import os
from datetime import datetime, timezone
from typing import Any

import boto3

try:  # pragma: no cover - exercised via one of the two import paths
    from eol.remote_data import refresh
except ImportError:  # pragma: no cover
    from src.eol.remote_data import refresh

logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)


def handler(event: Any, context: Any) -> dict[str, Any]:
    """Copy the published data into the data bucket when it is newer and passes every check."""
    result = refresh(
        os.environ["DATA_SOURCE_URL"],
        os.environ["DATA_BUCKET"],
        boto3.client("s3"),
        datetime.now(timezone.utc).date(),
    )
    logger.info("data refresh: %s", result)
    return result
