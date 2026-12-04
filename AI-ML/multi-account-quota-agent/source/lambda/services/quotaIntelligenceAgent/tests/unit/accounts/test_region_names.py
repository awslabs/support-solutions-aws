# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Region-name check: the same names as the old regular expression, but bounded and without a repeated group.

The old check was a regular expression with a repeated group and no length limit. The check now refuses text longer than
MAX_REGION_LENGTH and compares the parts that sit between hyphens. The old expression is kept in these tests only as a reference
oracle, and only for short inputs. It is assembled from parts because the production code no longer contains it. The tests
compare both checks on every short string over a small alphabet.
"""

import itertools
import re
import time

import pytest

from accounts.models import MAX_REGION_LENGTH, is_valid_region
from pipeline import orchestrator

_OLD = re.compile('^[a-z]{2}(' + '-[a-z]+' + ')+-[0-9]{1,2}' + '\\Z')

VALID = [
    'us-east-1', 'us-east-2', 'us-west-1', 'us-west-2', 'eu-west-1', 'eu-central-1', 'eu-north-1', 'eu-south-2',
    'ap-southeast-4', 'ap-southeast-5', 'ap-northeast-3', 'ap-south-2', 'sa-east-1', 'af-south-1', 'me-central-1',
    'il-central-1', 'mx-central-1', 'ca-west-1', 'us-gov-west-1', 'us-gov-east-1', 'cn-north-1', 'cn-northwest-1',
    'us-iso-east-1', 'us-iso-west-1', 'us-isob-east-1', 'eu-isoe-west-1', 'eu-isof-south-1',
    'us-east-10',  # two digits are accepted, as before
]
INVALID = [
    '', ' ', 'us-east-', 'us-east', 'us-east-1\n', ' us-east-1', 'us-east-1 ', 'US-east-1', 'us-East-1', 'us--east-1',
    '-us-east-1', 'u-east-1', 'usa-east-1', 'us-east-123', 'us-east-x', 'us-1', 'us-1-1', 'mars-1', 'us east',
    'us-east-1-', 'us-eást-1', 'us-east-٣', 'us_east_1', 'us-east-1;ls', None, 12, ['us-east-1'],
]


@pytest.mark.parametrize('name', VALID)
def test_every_real_region_id_is_accepted(name):
    assert is_valid_region(name) is True
    assert _OLD.match(name)


@pytest.mark.parametrize('name', INVALID)
def test_malformed_names_are_refused(name):
    assert is_valid_region(name) is False


def test_the_longest_region_id_is_well_inside_the_cap():
    assert max(len(name) for name in VALID) <= 15 < MAX_REGION_LENGTH


def test_text_over_the_cap_is_refused_even_when_the_shape_fits():
    name = 'ab' + '-a' * 20 + '-1'
    assert len(name) > MAX_REGION_LENGTH
    assert _OLD.match(name)  # the old expression accepted it; this is the one intended difference
    assert is_valid_region(name) is False
    padded = 'us-' + 'a' * (MAX_REGION_LENGTH - 5) + '-1'
    assert len(padded) == MAX_REGION_LENGTH and is_valid_region(padded) is True
    assert is_valid_region(padded + 'a') is False


def _cap_pair():
    """Two names of valid shape whose only difference is one extra letter in the middle part: 32 and 33 characters."""
    return 'us-' + 'a' * 27 + '-1', 'us-' + 'a' * 28 + '-1'


def test_the_cap_is_exactly_32_characters():
    assert MAX_REGION_LENGTH == 32
    at_cap, over_cap = _cap_pair()
    assert (len(at_cap), len(over_cap)) == (32, 33)
    assert _OLD.match(at_cap) and _OLD.match(over_cap)  # same shape: the old expression accepts both
    assert is_valid_region(at_cap) is True
    assert is_valid_region(over_cap) is False


def test_the_cap_is_exactly_32_characters_with_several_parts_and_two_digits():
    at_cap = 'ab-' + 'cdefg-' * 4 + 'hi-12'
    over_cap = 'ab-' + 'cdefg-' * 4 + 'hij-12'
    assert (len(at_cap), len(over_cap)) == (32, 33)
    assert _OLD.match(at_cap) and _OLD.match(over_cap)
    assert is_valid_region(at_cap) is True
    assert is_valid_region(over_cap) is False


def test_same_answer_as_the_old_expression_on_every_short_string():
    checked = 0
    for length in range(0, 9):
        for chars in itertools.product('ab-1A', repeat=length):
            text = ''.join(chars)
            assert is_valid_region(text) == bool(_OLD.match(text)), text
            checked += 1
    assert checked > 400_000


@pytest.mark.parametrize('text', [
    'ab' + '-a' * 60000 + '!',
    'ab-' + 'a' * 120000 + '!',
    'ab' + '-aa' * 40000 + '-',
    'ab' + '-aaaaaaaaaa' * 10000 + 'x',
    'a' * 131072,
    '-' * 131072,
])
def test_pathological_input_is_refused_at_once(text):
    started = time.perf_counter()
    assert is_valid_region(text) is False
    assert time.perf_counter() - started < 0.5


def test_the_orchestrator_uses_the_same_check(monkeypatch):
    assert not hasattr(orchestrator, '_REGION')
    assert orchestrator.is_valid_region is is_valid_region
