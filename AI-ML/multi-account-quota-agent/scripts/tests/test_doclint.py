# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The documentation linters themselves (doclint.py): each rule fires on a bad input and stays quiet on a good one."""

import hashlib

import doclint

GOOD_DIAGRAM = """```mermaid
flowchart LR
  subgraph hub["Hub account"]
    api["API Gateway (WAF)"] --> agent["Agent Lambda"]
  end
  user --> api
```
"""


def test_a_good_diagram_has_no_problem():
    assert doclint.mermaid_problems(GOOD_DIAGRAM) == []


def test_unknown_diagram_type_and_empty_block():
    assert "first line starts with 'pie'" in doclint.mermaid_problems("```mermaid\npie\n```\n")[0]
    assert "empty" in doclint.mermaid_problems("```mermaid\n\n```\n")[0]
    for kind in ("flowchart TD", "graph LR", "sequenceDiagram", "stateDiagram-v2"):
        assert doclint.mermaid_problems(f"```mermaid\n{kind}\n```\n") == []


def test_an_unclosed_subgraph_is_reported():
    text = '```mermaid\nflowchart LR\n  subgraph a["A"]\n    x --> y\n```\n'
    assert doclint.mermaid_problems(text) == ["mermaid block 1: 1 subgraph(s) but 0 'end' line(s)"]


def test_a_long_subgraph_title_is_reported_at_29_characters_but_not_at_28():
    ok, long_ = "A" * 28, "A" * 29
    assert doclint.mermaid_problems(f'```mermaid\nflowchart LR\n  subgraph s["{ok}"]\n    x\n  end\n```\n') == []
    assert "29 characters" in doclint.mermaid_problems(f'```mermaid\nflowchart LR\n  subgraph s["{long_}"]\n    x\n  end\n```\n')[0]
    assert "29 characters" in doclint.mermaid_problems(f"```mermaid\nflowchart LR\n  subgraph {long_}\n    x\n  end\n```\n")[0]


def test_special_characters_in_a_label_must_be_quoted():
    assert "must be quoted" in doclint.mermaid_problems("```mermaid\nflowchart LR\n  a[CloudFront / S3] --> b\n```\n")[0]
    assert "must be quoted" in doclint.mermaid_problems("```mermaid\nflowchart LR\n  a[Lambda (agent)] --> b\n```\n")[0]
    assert doclint.mermaid_problems('```mermaid\nflowchart LR\n  a["CloudFront / S3"] --> b["Lambda (agent)"]\n```\n') == []


def test_prose_rules_fire_once_per_kind():
    assert doclint.style_problems("Fine text with `code`.\n") == []
    assert doclint.style_problems("a \u2014 b") == ["contains an em dash"]
    assert doclint.style_problems("a \u2013 b") == ["contains an en dash"]
    assert doclint.style_problems("Done \U0001F600") == ["contains an emoji"]
    assert "exclamation prose" in doclint.style_problems("It works!\n")[0]
    banned = "white" + "list"
    assert f"non-inclusive term '{banned}'" in doclint.style_problems(f"Use a {banned}.\n")[0]
    assert "workload template" in doclint.style_problems("A workload template is not offered.\n")[0]
    assert "'org' in prose" in doclint.style_problems("Register the org first.\n")[0]


def test_code_urls_and_images_are_not_prose():
    text = "Run `x != y` and `!Ref Thing`, see https://example.com/a!b and ![alt](img.png).\n\n```bash\necho hi! # not prose\n```\n"
    assert doclint.style_problems(text) == []
    assert doclint.style_problems("The `org_managed` error and org-managed members.\n") == []
    assert doclint.style_problems("See opensource.org for the license text.\n") == []


def test_a_listed_term_is_reported_in_prose_but_not_in_code(monkeypatch):
    """A stand-in word replaces the digest list, so this test spells no real term. Code spans and fenced blocks are not prose."""
    monkeypatch.setattr(doclint, "NON_INCLUSIVE_DIGESTS", frozenset({hashlib.sha256(b"pineapple").hexdigest()}))
    assert doclint.style_problems("A pineapple in prose.\n") == ["uses the non-inclusive term 'pineapple'"]
    assert doclint.style_problems("A `pineapple` in a code span.\n\n```bash\necho pineapple\n```\n") == []
    assert doclint.style_problems("A pineapples in prose.\n") == []


def test_the_name_prefixes_every_problem():
    assert doclint.style_problems("a \u2014 b", "docs/X.md") == ["docs/X.md: contains an em dash"]
