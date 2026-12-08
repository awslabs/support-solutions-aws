# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Load a CloudFormation template as plain data for contract tests."""

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent


class _Loader(yaml.SafeLoader):
    """Reads CloudFormation short-form tags (!Ref, !Sub, ...) as plain data."""


def _tag(loader, suffix, node):
    # CloudFormation's long form: !Ref stays Ref, every other tag is Fn::<name>.
    suffix = suffix if suffix == "Ref" else f"Fn::{suffix}"
    if isinstance(node, yaml.ScalarNode):
        return {suffix: loader.construct_scalar(node)}
    if isinstance(node, yaml.SequenceNode):
        return {suffix: loader.construct_sequence(node)}
    return {suffix: loader.construct_mapping(node)}


_Loader.add_multi_constructor("!", _tag)


def load_template(name: str) -> dict:
    loader = _Loader((ROOT / name).read_text())  # a SafeLoader subclass, so no arbitrary objects are built
    try:
        return loader.get_single_data()
    finally:
        loader.dispose()


def find_statements(node, sid: str) -> list[dict]:
    """Every policy statement with the given Sid, wherever it sits in the tree."""
    found = []
    if isinstance(node, dict):
        if node.get("Sid") == sid:
            found.append(node)
        for value in node.values():
            found.extend(find_statements(value, sid))
    elif isinstance(node, list):
        for value in node:
            found.extend(find_statements(value, sid))
    return found
