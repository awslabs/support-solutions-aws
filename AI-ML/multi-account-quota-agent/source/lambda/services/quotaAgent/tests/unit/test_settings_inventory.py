# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Every environment variable the runtime code reads is listed in settings.KNOWN_ENVIRONMENT."""

import ast
import pathlib

from settings import KNOWN_ENVIRONMENT

SRC_DIR = pathlib.Path(__file__).resolve().parents[2] / 'src'
READERS = {'get', 'getenv', 'env_int', '_env_int', '_env_positive'}
# Set by the code itself for third-party libraries, never read as configuration.
WRITTEN_NOT_READ = {'OTEL_PYTHON_CONTEXT', 'OTEL_SDK_DISABLED'}
# Names listed in KNOWN_ENVIRONMENT before the code that reads them exists. A name leaves this set in the change that starts
# reading it; the set is empty today.
PENDING_ENV = set()


def variables_read():
    found = {}
    for path in SRC_DIR.rglob('*.py'):
        for node in ast.walk(ast.parse(path.read_text())):
            name = None
            if isinstance(node, ast.Call) and node.args and isinstance(node.args[0], ast.Constant) \
                    and isinstance(node.args[0].value, str):
                func = node.func
                if isinstance(func, ast.Attribute) and func.attr in READERS and (
                        func.attr != 'get' or ast.unparse(func.value) in ('os.environ', 'environ')):
                    name = node.args[0].value
                elif isinstance(func, ast.Name) and func.id in READERS - {'get'}:
                    name = node.args[0].value
            elif isinstance(node, ast.Subscript) and ast.unparse(node.value) == 'os.environ' \
                    and isinstance(node.slice, ast.Constant):
                name = node.slice.value
            if name and name.isupper():
                found.setdefault(name, []).append(str(path.relative_to(SRC_DIR)))
    return found


def test_every_variable_the_code_reads_is_in_the_inventory():
    unlisted = {k: v for k, v in variables_read().items() if k not in KNOWN_ENVIRONMENT and k not in WRITTEN_NOT_READ}
    assert not unlisted, f'add these to settings.KNOWN_ENVIRONMENT: {unlisted}'


def test_the_inventory_has_no_stale_entries():
    assert PENDING_ENV <= set(KNOWN_ENVIRONMENT), sorted(PENDING_ENV - set(KNOWN_ENVIRONMENT))
    stale = set(KNOWN_ENVIRONMENT) - set(variables_read()) - PENDING_ENV
    assert not stale, f'no code reads these any more: {sorted(stale)}'
