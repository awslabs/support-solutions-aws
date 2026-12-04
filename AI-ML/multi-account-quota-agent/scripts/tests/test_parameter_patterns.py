# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""No AllowedPattern of the spoke templates repeats a group without an upper bound.

A repeated group such as ``(-[a-z]+)+`` takes exponential time in a backtracking engine when the group can match the same text in more
than one way, and a repeat count without a limit lets the accepted input grow without a limit. Every repeated group of a parameter
pattern carries a bound such as ``{1,16}``. The same rule is tested for the CDK parameters in
source/resources/__tests__/parameter-patterns.test.ts.
"""

import re

import pytest

from cfn_support import ONBOARDING, SPOKE, load_template, parse_template, require_template

UNBOUNDED = re.compile(r"\*|\+|\{\d+,\}")


def unbounded_groups(pattern: str) -> list:
    """Groups followed by ``*``, ``+`` or ``{n,}``. Escapes and character classes are skipped."""
    found, opened, i = [], [], 0
    while i < len(pattern):
        c = pattern[i]
        if c == "\\":
            i += 2
        elif c == "[":
            i += 1
            if pattern[i:i + 1] == "^":
                i += 1
            if pattern[i:i + 1] == "]":
                i += 1
            while i < len(pattern) and pattern[i] != "]":
                i += 2 if pattern[i] == "\\" else 1
            i += 1
        elif c == "(":
            opened.append(i)
            i += 1
        elif c == ")":
            start = opened.pop() if opened else 0
            i += 1
            if UNBOUNDED.match(pattern, i):
                found.append(pattern[start:i])
        else:
            i += 1
    return found


def patterns(template: dict) -> dict:
    return {name: spec["AllowedPattern"] for name, spec in template.get("Parameters", {}).items() if "AllowedPattern" in spec}


def test_the_check_finds_a_repeated_group_without_an_upper_bound_and_nothing_else():
    assert unbounded_groups("^[a-z]{2}(-[a-z]+)+-[0-9]{1,2}$") == ["(-[a-z]+)"]
    assert unbounded_groups("^$|^[0-9]{12}(,[0-9]{12})*$") == ["(,[0-9]{12})"]
    assert unbounded_groups("^(a|b(c)){2,}$") == ["(a|b(c))"]
    assert unbounded_groups("^[a-z]{2}(-[a-z]+){1,16}-[0-9]{1,2}$") == []
    assert unbounded_groups("^[0-9]{12}(,[0-9]{12}){0,24}$") == []
    assert unbounded_groups(r"^(rate|cron)\(.+\)$") == []
    assert unbounded_groups(r"^[(]+[^)]+\)+(x)?$") == []


@pytest.mark.parametrize("path", [SPOKE, ONBOARDING], ids=["spoke", "onboarding"])
def test_no_parameter_pattern_repeats_a_group_without_an_upper_bound(path):
    template = load_template(require_template(path))
    found = patterns(template)
    assert found
    assert {name: unbounded_groups(pattern) for name, pattern in found.items() if unbounded_groups(pattern)} == {}


def test_the_spoke_template_inside_the_onboarding_template_follows_the_same_rule():
    body = load_template(require_template(ONBOARDING))["Resources"]["SpokeStackSet"]["Properties"]["TemplateBody"]
    found = patterns(parse_template(body))
    assert found
    assert {name: unbounded_groups(pattern) for name, pattern in found.items() if unbounded_groups(pattern)} == {}
