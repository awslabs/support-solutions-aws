# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Alias package that lets `src.<module>` and the bare `<module>` import styles share one module object.

The Lambda bundle copies the contents of src/ to the bundle root, so runtime code imports modules by their
bare names (`from agent.core import ...`) while the handlers wired by the stack use the package prefix
(`src.audit.exporter.handler`). Without this package the two spellings would load every module twice, and
module-level state such as context variables would silently diverge between them.
"""

import importlib
import importlib.abc
import importlib.util
import sys

_PREFIX = __name__ + "."


class _AliasLoader(importlib.abc.Loader):
    """Hands out the already-imported bare module under its prefixed name."""

    def __init__(self):
        self._original_spec = None

    def create_module(self, spec):
        module = importlib.import_module(spec.name[len(_PREFIX):])
        self._original_spec = module.__spec__
        return module

    def exec_module(self, module):
        # The import system overwrites __spec__ on the module it receives; put the real one back.
        module.__spec__ = self._original_spec


class _AliasFinder(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path, target=None):
        if not fullname.startswith(_PREFIX):
            return None
        try:
            bare_spec = importlib.util.find_spec(fullname[len(_PREFIX):])
        except (ImportError, ValueError):
            return None
        if bare_spec is None:
            return None
        return importlib.util.spec_from_loader(
            fullname, _AliasLoader(), is_package=bare_spec.submodule_search_locations is not None
        )


if not any(isinstance(finder, _AliasFinder) for finder in sys.meta_path):
    sys.meta_path.insert(0, _AliasFinder())
