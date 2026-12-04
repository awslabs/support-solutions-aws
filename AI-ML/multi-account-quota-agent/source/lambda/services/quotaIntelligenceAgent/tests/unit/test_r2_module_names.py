# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The three things called `workloads` are kept apart at every import site.

  * the top-level package `workloads` (the store, the snapshots, the scan scope), imported as `workload_package` or by name
  * the route module `api.workloads`, imported as `workload_routes` (lambda_handler.py alone binds the bare name, because its
    route table reads `workloads.list_workloads`)
  * the tool module `tools.workloads`, reached through `from . import workloads` inside the `tools` package only

A module that needs two of them must give one an alias; a module that imports the package must not also bind the bare name to a
route module. The Lambda bundle copies `src/*` flat, so the package and the route module are different modules there too.
"""

import ast
import pathlib

import workloads as workload_package
from agent.prompts import workload_line
from api import workloads as workload_routes
from tools import workloads as workload_tools
from workloads.models import WorkloadScope

SRC = pathlib.Path(__file__).resolve().parents[2] / 'src'


def imports_of(path):
    """(kind, bound name) for every import of something called workloads in one module."""
    found = []
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == 'workloads':
                    found.append(('package', alias.asname or 'workloads'))
        elif isinstance(node, ast.ImportFrom):
            for alias in node.names:
                if node.module == 'api' and alias.name == 'workloads':
                    found.append(('routes', alias.asname or 'workloads'))
                elif node.module is None and node.level == 1 and alias.name == 'workloads':
                    found.append(('tools', alias.asname or 'workloads'))
    return found


def test_the_three_modules_are_three_modules():
    assert workload_package.__name__ == 'workloads'
    assert workload_routes.__name__ == 'api.workloads'
    assert workload_tools.__name__ == 'tools.workloads'
    assert len({id(workload_package), id(workload_routes), id(workload_tools)}) == 3


def test_no_module_mixes_up_the_three_modules_called_workloads():
    """One test for the three rules, so that a break names the module and the rule."""
    offenders = []
    for path in sorted(SRC.rglob('*.py')):
        where = str(path.relative_to(SRC))
        bound = imports_of(path)
        names = [name for _, name in bound]
        if len(set(kind for kind, _ in bound)) > 1 and len(names) != len(set(names)):
            offenders.append(f'{where} imports two of them under one name')
        for kind, name in bound:
            if kind == 'routes' and name == 'workloads' and path.name != 'lambda_handler.py':
                offenders.append(f'{where} binds the bare name to the route module')
        if len({kind for kind, name in bound if name == 'workloads'}) > 1:
            offenders.append(f'{where} binds the bare name to more than one of them')
    assert not offenders, offenders


def test_both_renderers_of_the_workload_line_say_the_same_thing():
    """prompts.workload_line and WorkloadScope.prompt_line are two
    implementations of the one sentence that tells the model which workload the user is working on; the prompt uses the first."""
    scopes = [
        WorkloadScope('web-1b98', 'Web tier', ('ec2', 'lambda'), ('self', '210987654321'), ()),
        WorkloadScope('big-aa11', 'Big', tuple(f'svc{n}' for n in range(30)), tuple(str(n) for n in range(1000)), ('eu-west-1', 'us-east-1')),
    ]
    for scope in scopes:
        assert workload_line(scope) == scope.prompt_line()
