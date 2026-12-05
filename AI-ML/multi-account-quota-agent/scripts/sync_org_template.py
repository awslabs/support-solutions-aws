#!/usr/bin/env python3
# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Keep the inline body of the organization onboarding template equal to the spoke template.

``spoke/multi-account-quota-agent-org-onboarding.template.yaml`` creates a service-managed StackSet whose ``TemplateBody`` is the
spoke template, copied inline with eight spaces of indentation (a StackSet cannot reference a file, and a public URL is
not an accepted template location). This script rewrites that copy, or with ``--check`` only compares it:

    python scripts/sync_org_template.py            # rewrite the copy when it differs
    python scripts/sync_org_template.py --check    # exit 1 when it differs, change nothing

The comparison is by text: the lines after ``      TemplateBody: |``, with eight spaces removed from every
non-empty line, must equal the spoke file byte for byte. Blank lines stay empty. The copy ends at the first non-empty
line that is indented by fewer than eight spaces (the next section of the template), with one blank line before it.

Exit status: 0 the copy is current (or was rewritten), 1 ``--check`` found a difference, 2 a file is missing or has an
unexpected shape (no marker, a limit exceeded, carriage returns, a ``Transform`` in the spoke template).

Only the standard library is used; the script makes no network or AWS call.
"""

import argparse
import difflib
import sys
from pathlib import Path
from typing import List, Optional, Sequence, Tuple

REPO = Path(__file__).resolve().parents[1]
SPOKE_FILE = REPO / "spoke" / "multi-account-quota-agent-spoke.template.yaml"
ONBOARDING_FILE = REPO / "spoke" / "multi-account-quota-agent-org-onboarding.template.yaml"

MARKER = "      TemplateBody: |"
INDENT = " " * 8
# The inline body must stay well under the 51,200 byte StackSets limit, and the outer file under the same limit of a
# template passed to CloudFormation without an S3 bucket.
MAX_BODY_BYTES = 40_000
MAX_TEMPLATE_BYTES = 51_200


class TemplateError(Exception):
    """A file is missing or does not have the shape this script relies on."""


def read_text(path: Path) -> str:
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise TemplateError(f"cannot read {path}: {exc.strerror or exc}") from exc
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise TemplateError(f"{path} is not UTF-8 text") from exc
    if "\r" in text:
        raise TemplateError(f"{path} contains carriage returns; use LF line endings")
    return text


def check_spoke(spoke: str, name: str = "spoke template") -> None:
    if not spoke.endswith("\n") or spoke.endswith("\n\n"):
        raise TemplateError(f"the {name} must end with exactly one newline")
    if any(line.startswith("Transform:") for line in spoke.split("\n")):
        raise TemplateError(f"the {name} has a Transform; service-managed StackSets reject macros and transforms")
    size = len(spoke.encode("utf-8"))
    if size > MAX_BODY_BYTES:
        raise TemplateError(f"the {name} is {size} bytes; the inline body is limited to {MAX_BODY_BYTES}")


def locate_body(lines: List[str]) -> Tuple[int, int]:
    """Return (first, end): lines[first:end] is the indented body, ``end`` excludes trailing blank lines."""
    markers = [i for i, line in enumerate(lines) if line.rstrip() == MARKER]
    if len(markers) != 1:
        raise TemplateError(f"expected exactly one line '{MARKER.strip()}' in the onboarding template, found {len(markers)}")
    first = markers[0] + 1
    end = first
    last = first
    while end < len(lines) and (lines[end] == "" or lines[end].startswith(INDENT)):
        end += 1
        if lines[end - 1] != "":
            last = end
    end = last
    return first, end


def extract_body(onboarding: str) -> str:
    """The inline body as the template text stores it, with the indentation removed (ends with one newline)."""
    lines = onboarding.split("\n")
    first, end = locate_body(lines)
    body = [line[len(INDENT):] if line else "" for line in lines[first:end]]
    return "\n".join(body) + "\n" if body else ""


def render(onboarding: str, spoke: str) -> str:
    """The onboarding text with its inline body replaced by the spoke template."""
    lines = onboarding.split("\n")
    first, end = locate_body(lines)
    stop = end
    while stop < len(lines) and lines[stop] == "":
        stop += 1
    body = [INDENT + line if line else "" for line in spoke.rstrip("\n").split("\n")]
    tail = lines[stop:]
    # one blank line before the next section; at the end of the file only the final newline
    rest = [""] + tail if tail else [""]
    return "\n".join(lines[:first] + body + rest)


def difference(expected: str, found: str, limit: int = 24) -> str:
    diff = list(
        difflib.unified_diff(
            expected.split("\n"), found.split("\n"), "spoke template", "inline body", lineterm="", n=1
        )
    )
    shown = diff[:limit]
    if len(diff) > limit:
        shown.append(f"... {len(diff) - limit} more diff lines")
    return "\n".join(shown)


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Keep the inline StackSet body equal to the spoke template.")
    parser.add_argument("--check", action="store_true", help="compare only; exit 1 when the copy differs")
    parser.add_argument("--spoke", type=Path, default=SPOKE_FILE, help="the spoke template (default: spoke/)")
    parser.add_argument("--onboarding", type=Path, default=ONBOARDING_FILE, help="the onboarding template to check or rewrite")
    args = parser.parse_args(argv)

    try:
        spoke = read_text(args.spoke)
        onboarding = read_text(args.onboarding)
        check_spoke(spoke)
        current = extract_body(onboarding)
        wanted = onboarding if current == spoke else render(onboarding, spoke)
        size = len(wanted.encode("utf-8"))
        if size > MAX_TEMPLATE_BYTES:
            raise TemplateError(f"the onboarding template would be {size} bytes; the limit is {MAX_TEMPLATE_BYTES}")
    except TemplateError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    if current == spoke:
        print(f"ok: the inline body equals {args.spoke.name} ({len(spoke.encode('utf-8'))} bytes)")
        return 0
    if args.check:
        print("the inline body of the onboarding template differs from the spoke template:", file=sys.stderr)
        print(difference(spoke, current), file=sys.stderr)
        print("run: python scripts/sync_org_template.py", file=sys.stderr)
        return 1
    args.onboarding.write_text(wanted, encoding="utf-8", newline="\n")
    print(f"rewrote the inline body of {args.onboarding.name} from {args.spoke.name} ({len(spoke.encode('utf-8'))} bytes)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
