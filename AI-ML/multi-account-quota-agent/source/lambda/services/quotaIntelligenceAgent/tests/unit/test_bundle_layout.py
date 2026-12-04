# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Every module imports in the two layouts the deployed bundle offers, exactly as the bundle builds them.

The Lambda bundle copies the contents of src/ to the bundle root (flat layout: `import audit.writer`) and adds
a tiny `src` alias package (source/resources/bundling/src-alias) so that handlers wired as
`src.audit.exporter.handler` and `src.fleet.scanner.handler` resolve to the very same module objects.
Runtime code therefore uses bare imports only. These tests build that layout in a temporary directory and
import everything in a clean interpreter whose only application path is the bundle, so a module that depends
on something that exists only in the repository tree (tests helpers, `src.` imports, the working directory)
fails here and not in the cloud.
"""

import ast
import os
import pathlib
import shutil
import subprocess  # nosec B404 - fixed argument lists, no shell
import sys
import textwrap

import pytest

AGENT_DIR = pathlib.Path(__file__).resolve().parents[2]
SRC_DIR = AGENT_DIR / 'src'
REPO_ROOT = AGENT_DIR.parents[3]
ALIAS_FILE = pathlib.Path(os.environ.get(
    'QS_SRC_ALIAS_FILE', REPO_ROOT / 'source' / 'resources' / 'bundling' / 'src-alias' / '__init__.py'))


def module_names():
    """Dotted names of every importable module under src/, as seen from the bundle root."""
    names = []
    for path in sorted(SRC_DIR.rglob('*.py')):
        relative = path.relative_to(SRC_DIR).with_suffix('')
        parts = relative.parts
        if parts == ('__init__',):
            continue
        names.append('.'.join(parts[:-1] if parts[-1] == '__init__' else parts))
    return names


@pytest.fixture(scope='module')
def bundle(tmp_path_factory):
    if not ALIAS_FILE.exists():
        pytest.skip(f'src alias package not present at {ALIAS_FILE} (it ships on the infra branch); '
                    'set QS_SRC_ALIAS_FILE to run this test without it')
    root = tmp_path_factory.mktemp('bundle')
    shutil.copytree(SRC_DIR, root, dirs_exist_ok=True,
                    ignore=shutil.ignore_patterns('__pycache__', '*.pyc', '*.starter'))
    alias_dir = root / 'src'
    alias_dir.mkdir(exist_ok=True)
    shutil.copyfile(ALIAS_FILE, alias_dir / '__init__.py')
    return root


def run_in_bundle(bundle, code, **env):
    """Run code in a fresh interpreter: cwd and PYTHONPATH are the bundle, nothing from the repository."""
    environment = {k: v for k, v in os.environ.items() if k not in ('PYTHONPATH', 'AWS_PROFILE')}
    environment.update({'PYTHONPATH': str(bundle), 'AWS_DEFAULT_REGION': 'us-east-1', 'AWS_REGION': 'us-east-1',
                        'AWS_ACCESS_KEY_ID': 'testing', 'AWS_SECRET_ACCESS_KEY': 'testing',  # nosec B105 - test value, not a credential
                        'PYTHONDONTWRITEBYTECODE': '1', **env})
    return subprocess.run([sys.executable, '-c', textwrap.dedent(code)], cwd=bundle, env=environment,  # nosec B603 - fixed list, no shell  # nosemgrep: python.lang.security.audit.dangerous-subprocess-use-audit.dangerous-subprocess-use-audit
                          capture_output=True, text=True, timeout=120)


def test_runtime_code_uses_bare_imports_only():
    offenders = []
    for path in SRC_DIR.rglob('*.py'):
        for node in ast.walk(ast.parse(path.read_text())):
            names = [a.name for a in node.names] if isinstance(node, ast.Import) else \
                [node.module or ''] if isinstance(node, ast.ImportFrom) and node.level == 0 else []
            offenders += [f'{path.relative_to(SRC_DIR)}: {n}' for n in names if n == 'src' or n.startswith('src.')]
    assert not offenders, f'runtime modules must import bare names, not the src alias: {offenders}'


def test_no_import_fallbacks_remain_in_runtime_code():
    allowed = {
        # Optional third-party packages, not our own modules.
        ('lambda_handler.py', 'opentelemetry'),
        ('api/slack.py', 'slack_bolt'),
        ('integrations/slack_handler.py', 'slack_bolt'),
    }
    offenders = []
    for path in SRC_DIR.rglob('*.py'):
        relative = str(path.relative_to(SRC_DIR))
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            if not isinstance(node, ast.Try):
                continue
            catches_import = any(
                isinstance(h.type, ast.Name) and h.type.id in ('ImportError', 'ModuleNotFoundError')
                or isinstance(h.type, ast.Tuple) and any(getattr(e, 'id', '') == 'ImportError' for e in h.type.elts)
                for h in node.handlers)
            if catches_import and not any(relative == r and mod in ast.unparse(node) for r, mod in allowed):
                offenders.append(f'{relative}:{node.lineno}')
    assert not offenders, f'try/except ImportError fallbacks found in runtime code: {offenders}'


def test_every_module_imports_in_the_flat_bundle_layout_and_through_the_src_alias(bundle):
    names = module_names()
    result = run_in_bundle(bundle, f'''
        import importlib, pathlib, sys
        bundle = pathlib.Path({str(bundle)!r}).resolve()
        for name in {names!r}:
            flat = importlib.import_module(name)
            aliased = importlib.import_module('src.' + name)
            assert aliased is flat, f"src.{{name}} is not the same module object as {{name}}"
            where = pathlib.Path(flat.__file__).resolve()
            assert bundle in where.parents, f"{{name}} was loaded from outside the bundle: {{where}}"
        print("imported", len({names!r}), "modules")
    ''')
    assert result.returncode == 0, result.stderr[-3000:]
    assert f'imported {len(names)} modules' in result.stdout


@pytest.mark.parametrize('handler_path', [
    'src.audit.exporter.handler',   # AuditExporter Lambda
    'src.fleet.scanner.handler',    # FleetScanner Lambda
    'lambda_handler.handler',       # agent Lambda
])
def test_lambda_handler_paths_resolve_in_a_clean_interpreter_with_only_the_bundle(bundle, handler_path):
    """What the Lambda runtime does with the configured handler string."""
    module_path, function = handler_path.rsplit('.', 1)
    result = run_in_bundle(bundle, f'''
        import importlib
        module = importlib.import_module({module_path!r})
        assert callable(getattr(module, {function!r})), "handler is not callable"
    ''')
    assert result.returncode == 0, result.stderr[-3000:]


def test_the_exporter_and_scanner_do_not_need_the_agents_flat_layout_extras(bundle):
    """S8: only the exporter's and scanner's own import closure is on the path; tests, scripts and the repo are not."""
    result = run_in_bundle(bundle, '''
        import sys
        import src.audit.exporter, src.fleet.scanner
        paths = [p for p in sys.path if p and "quotaIntelligenceAgent" in p]
        assert not paths, paths
        loaded = sorted(m for m in sys.modules if m.split(".")[0] in ("tests", "conftest"))
        assert not loaded, loaded
    ''')
    assert result.returncode == 0, result.stderr[-3000:]
