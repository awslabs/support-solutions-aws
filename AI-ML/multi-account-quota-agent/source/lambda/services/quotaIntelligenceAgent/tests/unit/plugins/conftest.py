# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Fixtures for the plug-in tests."""

import pytest

from tests.unit.plugins.stubs import StubbedFactory, make_finding


@pytest.fixture
def factory():
    return StubbedFactory()


@pytest.fixture
def finding_factory():
    return make_finding
