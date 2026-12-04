# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Helpers of the documentation tests: where the published documents are, how to read them, and what the code declares.

The tests run on the development tree and on a published tree (set ``QS_REPO_ROOT`` to the published tree). Three files exist only in
a published tree: ``README.md`` (the development README is not published), ``docs/ARCHITECTURE.md`` and the agent README.
``is_development_tree`` tells the two apart; tests that need one of them skip with that reason on the development tree and fail
when the file is missing from a published tree.
"""

import ast
import os
import re
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Tuple

import pytest

ROOT = Path(os.environ.get("QS_REPO_ROOT", Path(__file__).resolve().parents[2]))
AGENT = "source/lambda/services/quotaIntelligenceAgent"
SRC = ROOT / AGENT / "src"
PARAMETERS_TS = ROOT / "source/resources/lib/service-quota-agent-parameters.ts"
LIB = ROOT / "source/resources/lib"

# Directories under docs/ that never hold a published document.
UNPUBLISHED_DIRS = ("docs/design",)


def is_development_tree() -> bool:
    """True for the working tree (it holds docs/design); false for a published tree, which has no internal design documents."""
    return (ROOT / "docs/design").exists()


def read(relative: str) -> str:
    return (ROOT / relative).read_text(encoding="utf-8")


def require_file(relative: str) -> str:
    """The text of a document, or a failure that names the missing file."""
    path = ROOT / relative
    if not path.exists():
        pytest.fail(f"{relative} is missing from this tree")
    return path.read_text(encoding="utf-8")


GENERATED_FILES = ("README.md", "docs/ARCHITECTURE.md")


def generated_file(relative: str) -> Optional[str]:
    """A file that only a published tree holds: its text; None on the development tree (its own README is not published, so it is never
    judged as a published document); a failure when a published tree lacks it."""
    if is_development_tree() and relative in GENERATED_FILES:
        return None
    path = ROOT / relative
    if path.exists():
        return path.read_text(encoding="utf-8")
    pytest.fail(f"{relative} is missing from this tree")


def skip_on_development_tree(relative: str) -> str:
    text = generated_file(relative)
    if text is None:
        pytest.skip(f"{relative} is not in the development tree; this check runs on a published tree (QS_REPO_ROOT)")
    return text


def published_documents() -> List[Path]:
    """Markdown files of the published repository that this tree holds: README (when generated), docs/*.md, scripts/README.md and friends."""
    found: List[Path] = []
    for relative in ("README.md", "CONTRIBUTING.md", "SECURITY.md", "CHANGELOG.md", "scripts/README.md"):
        path = ROOT / relative
        if path.exists() and not (relative == "README.md" and is_development_tree()):
            found.append(path)
    docs = ROOT / "docs"
    if docs.exists():
        for path in sorted(docs.rglob("*.md")):
            relative = path.relative_to(ROOT).as_posix()
            if not any(relative.startswith(prefix + "/") for prefix in UNPUBLISHED_DIRS):
                found.append(path)
    return found


def docs_pages() -> List[Path]:
    """The documents under docs/ (not docs/design), each of which must be linked from the README or the reference architecture."""
    return [p for p in sorted((ROOT / "docs").glob("*.md"))]


def strip_code(text: str) -> str:
    """Markdown without fenced blocks and inline code, for prose rules."""
    text = re.sub(r"```.*?```", "", text, flags=re.S)
    text = re.sub(r"~~~.*?~~~", "", text, flags=re.S)
    return re.sub(r"`[^`\n]*`", "", text)


def section(text: str, heading: str, level: int = 2) -> Optional[str]:
    """The body of a heading (up to the next heading of the same or a higher level), None when the heading is absent."""
    pattern = re.compile(rf"^{'#' * level}\s+{re.escape(heading)}\s*$", re.M)
    match = pattern.search(text)
    if not match:
        return None
    rest = text[match.end():]
    nxt = re.search(rf"^#{{1,{level}}}\s", rest, re.M)
    return rest[: nxt.start()] if nxt else rest


def headings(text: str, level: int = 2) -> List[str]:
    return re.findall(rf"^{'#' * level}\s+(.+?)\s*$", re.sub(r"```.*?```", "", text, flags=re.S), re.M)


# --- the stack parameters, read from the source as the README builder reads them --------------------------------------------------


def _call_arguments(text: str, open_index: int) -> List[str]:
    depth, quote, current, args = 0, None, [], []
    i = open_index
    while i < len(text):
        ch = text[i]
        if quote:
            current.append(ch)
            if ch == "\\":
                current.append(text[i + 1])
                i += 1
            elif ch == quote:
                quote = None
        elif ch in "\"'`":
            quote = ch
            current.append(ch)
        elif ch in "([{":
            depth += 1
            if depth > 1:
                current.append(ch)
        elif ch in ")]}":
            depth -= 1
            if depth == 0:
                args.append("".join(current).strip())
                return args
            current.append(ch)
        elif ch == "," and depth == 1:
            args.append("".join(current).strip())
            current = []
        else:
            current.append(ch)
        i += 1
    raise ValueError("unbalanced call")


def declared_parameters() -> Dict[str, Dict[str, str]]:
    """{name: {kind, description, default, allowedPattern, allowedValues, maxLength}} of every CloudFormation parameter in the stack source."""
    text = PARAMETERS_TS.read_text(encoding="utf-8")
    found: Dict[str, Dict[str, str]] = {}
    for match in re.finditer(r'\b(text|number)\(\s*"([A-Za-z0-9]+)"', text):
        args = _call_arguments(text, text.index("(", match.start()))
        literal = re.fullmatch(r'"((?:[^"\\]|\\.)*)"', args[1].strip())
        options = args[2] if len(args) > 2 else ""
        entry = {"kind": match.group(1), "description": literal.group(1) if literal else "<not a single literal>"}
        if match.group(1) == "number":
            entry["default"] = args[2].strip() if len(args) > 2 else ""
        else:
            for key in ("default", "allowedPattern"):
                value = re.search(rf'{key}:\s*"((?:[^"\\]|\\.)*)"', options)
                if value:
                    entry[key] = value.group(1)
            values = re.search(r"allowedValues:\s*\[([^\]]*)\]", options)
            if values:
                entry["allowedValues"] = values.group(1)
            length = re.search(r"maxLength:\s*(\d+)", options)
            if length:
                entry["maxLength"] = length.group(1)
        found[match.group(2)] = entry
    retention = re.search(r'new CfnParameter\(stack, "(LogRetentionDays)"', text)
    if retention:
        found["LogRetentionDays"] = {"kind": "number", "description": "", "default": ""}
    return found


# --- constants, read from the backend source without importing it -------------------------------------------------------------


def _evaluate(node: ast.AST):
    if isinstance(node, ast.Constant):
        return node.value
    if isinstance(node, ast.BinOp):
        left, right = _evaluate(node.left), _evaluate(node.right)
        operations = {ast.Add: lambda a, b: a + b, ast.Sub: lambda a, b: a - b, ast.Mult: lambda a, b: a * b, ast.FloorDiv: lambda a, b: a // b,
                      ast.Div: lambda a, b: a / b, ast.Pow: lambda a, b: a ** b}
        return operations[type(node.op)](left, right)
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
        return -_evaluate(node.operand)
    raise ValueError("not a literal")


def module_constants(*relative_paths: str) -> Dict[str, object]:
    """Module-level ``NAME = literal`` assignments of the given files (relative to the agent ``src/``)."""
    found: Dict[str, object] = {}
    for relative in relative_paths:
        path = SRC / relative
        if not path.exists():
            continue
        for node in ast.parse(path.read_text(encoding="utf-8")).body:
            targets = []
            if isinstance(node, ast.Assign):
                targets = [t.id for t in node.targets if isinstance(t, ast.Name)]
            elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.value is not None:
                targets = [node.target.id]
            if not targets:
                continue
            if "KNOWN_ENVIRONMENT" in targets and isinstance(node.value, ast.Dict):
                found.update(_environment_defaults(node.value))     # an environment variable counts as a constant with its code default
                continue
            try:
                value = _evaluate(node.value)
            except (ValueError, KeyError, TypeError):
                continue
            for name in targets:
                found.setdefault(name, value)
    return found


def _environment_defaults(table: ast.Dict) -> Dict[str, object]:
    """{NAME: default} of the settings table ``'NAME': ('default', group, description)``; numeric strings become numbers."""
    found: Dict[str, object] = {}
    for key, value in zip(table.keys, table.values):
        if isinstance(key, ast.Constant) and isinstance(value, ast.Tuple) and value.elts and isinstance(value.elts[0], ast.Constant):
            default = value.elts[0].value
            try:
                found[key.value] = float(default) if isinstance(default, str) else default
            except ValueError:
                found[key.value] = default
    return found


def backend_source() -> str:
    return "\n".join(p.read_text(encoding="utf-8") for p in sorted(SRC.rglob("*.py")))


def table_rows(text: str) -> Iterable[List[str]]:
    """Cells of every Markdown table row of ``text`` (the header and the separator row included)."""
    for line in text.splitlines():
        if line.startswith("|"):
            yield [cell.strip() for cell in line.strip().strip("|").split("|")]


def png_size(path: Path) -> Tuple[int, int]:
    """(width, height) of a PNG, from its IHDR chunk."""
    header = path.read_bytes()[:24]
    if header[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError(f"{path.name} is not a PNG")
    return int.from_bytes(header[16:20], "big"), int.from_bytes(header[20:24], "big")
