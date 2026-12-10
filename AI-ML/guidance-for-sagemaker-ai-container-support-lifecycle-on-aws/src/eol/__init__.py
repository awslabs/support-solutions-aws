# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Deterministic End-of-Life (EOL) resolver and classifier.

No I/O lives in this package. Functions take resolved inputs and return verdicts,
so the same inputs always produce the same output — the property that makes the
tool's output auditable.
"""
