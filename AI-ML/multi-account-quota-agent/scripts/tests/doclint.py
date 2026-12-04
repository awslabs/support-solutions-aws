# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Linters for the published documents: Mermaid blocks (``mermaid_problems``) and the wording rules (``style_problems``).

Pure functions on text, used by the documentation tests, so the rule set lives in one place.
"""

import hashlib
import re
from typing import List

MERMAID_KINDS = ("flowchart", "graph", "sequenceDiagram", "stateDiagram-v2")
SUBGRAPH_TITLE_MAX = 28
BLOCK = re.compile(r"```mermaid[ \t]*\n(.*?)```", re.S)
SUBGRAPH = re.compile(r"^\s*subgraph\s+(.*?)\s*$")
BRACKET_LABEL = re.compile(r'\[\s*([^\]"]*)\s*\]|\(\s*([^()"]*)\s*\)')   # an unquoted [..] or (..) label
SPECIAL_IN_LABEL = re.compile(r"[()/]")

EM_DASH, EN_DASH = "\u2014", "\u2013"
# Emoji and pictographs: the main blocks, plus the variation selector and the zero-width joiner that glue them.
EMOJI = re.compile("[\U0001F300-\U0001FAFF\U00002600-\U000027BF\U0001F000-\U0001F2FF\U0000FE0F\U0000200D\U00002B50\U00002B55\U00002705\U0000274C]")
# Non-inclusive terms (and their plurals), kept as SHA-256 digests so that this file and its tests stay free of them.
NON_INCLUSIVE_DIGESTS = frozenset(d.replace("-", "") for d in (
    "edbbba5e-dfc477e5-9bbde868-b28ad698-fa706537-8a037737-108453dd-501a87b1",
    "f15c9eca-aa3d6f37-d47dc0e6-cd959df2-cdfe5601-20bf5172-639a97ee-b925b836",
    "d9e9a7da-1936e01c-92e4f567-d3f6f718-932217f0-22353bdc-e4dda0e2-06e67788",
    "aed77dda-6cb71160-420a3773-e4a2a2db-ffd1a0fb-f07024f7-f44a5e20-50bbe560",
    "fc613b4d-fd6736a7-bd268c8a-0e74ed0d-1c04a959-f59dd74e-f2874983-fd443fc9",
    "9c0736a2-82d77e28-ea176f88-efa2ed4d-316a36f2-1e5f1e4b-2b5cdfcc-c7faea64",
    "183936b0-10c67d89-25410a45-04ac6175-3c89d462-b066b69b-b5c1ee04-19022413",
    "5055fa00-6e168c36-b3737a75-22949d1a-6fddad91-dd047030-03642bbb-31713d09",
    "32f729a8-f7f06ad0-7fc783db-2214738e-5b355aa4-f6f2c29e-846b5dff-46a18cef",
    "69e87e50-7b575a73-3a8ef418-6cd72437-d033d53e-40d413f7-b4109004-744daf71",
    "beca5c8d-fb06ee16-5bf539f9-e8fe1f14-539b08d7-6e12fa06-5c537d55-eb1eb82a",
    "476c2582-c2d71068-3f760e6f-16d7e8da-1046702c-a0141c11-c2329d68-10a8db7f",
))
WORD = re.compile(r"[a-z0-9]+")

# Phrases the wording rules forbid: a workload has no type or template, and prose says "organization", never "org".
FORBIDDEN_PHRASES = {
    "workload type": "a workload has no type",
    "workload types": "a workload has no type",
    "workload template": "there are no workload templates",
    "workload templates": "there are no workload templates",
}
ORG_IN_PROSE = re.compile(r"(?<![\w.-])org(?![\w-])")


def _without_code(text: str) -> str:
    text = re.sub(r"```.*?```", lambda m: "\n" * m.group(0).count("\n"), text, flags=re.S)
    return re.sub(r"`[^`\n]*`", "", text)


def mermaid_problems(text: str) -> List[str]:
    """Problems of the Mermaid blocks in ``text``: unknown diagram type, unclosed subgraph, long title, unquoted special labels."""
    problems = []
    for number, match in enumerate(BLOCK.finditer(text), 1):
        body = match.group(1)
        lines = [ln for ln in body.splitlines() if ln.strip() and not ln.strip().startswith("%%")]
        where = f"mermaid block {number}"
        if not lines:
            problems.append(f"{where}: empty")
            continue
        kind = lines[0].strip().split()[0].rstrip(";")
        if kind not in MERMAID_KINDS:
            problems.append(f"{where}: first line starts with {kind!r}, expected one of {', '.join(MERMAID_KINDS)}")
        opened = closed = 0
        for line in lines[1:]:
            stripped = line.strip()
            sub = SUBGRAPH.match(line)
            if sub:
                opened += 1
                title = sub.group(1)
                quoted = re.search(r'\[\s*"([^"]*)"\s*\]', title) or re.search(r'^"([^"]*)"$', title)
                bracketed = re.search(r"\[\s*([^\]\"]*)\s*\]", title)
                label = quoted.group(1) if quoted else (bracketed.group(1) if bracketed else title)
                if len(label) > SUBGRAPH_TITLE_MAX:
                    problems.append(f"{where}: subgraph title {label!r} has {len(label)} characters, at most {SUBGRAPH_TITLE_MAX}")
            elif stripped == "end":
                closed += 1
            elif kind in ("flowchart", "graph"):
                for label_match in BRACKET_LABEL.finditer(re.sub(r'"[^"]*"', '""', stripped)):
                    label = label_match.group(1) or label_match.group(2) or ""
                    if SPECIAL_IN_LABEL.search(label):
                        problems.append(f"{where}: label {label!r} contains '(', ')' or '/' and must be quoted")
        if opened != closed:
            problems.append(f"{where}: {opened} subgraph(s) but {closed} 'end' line(s)")
    return problems


def style_problems(text: str, name: str = "") -> List[str]:
    """Wording problems of one document: dashes, emoji, exclamation prose and non-inclusive words."""
    prefix = f"{name}: " if name else ""
    problems = []
    if EM_DASH in text:
        problems.append(f"{prefix}contains an em dash")
    if EN_DASH in text:
        problems.append(f"{prefix}contains an en dash")
    if EMOJI.search(text):
        problems.append(f"{prefix}contains an emoji")
    prose = _without_code(text)
    prose = re.sub(r"https?://\S+", "", prose)
    prose = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", prose)               # image syntax
    for number, line in enumerate(prose.splitlines(), 1):
        if re.search(r"[A-Za-z0-9)\]]!(?=\s|$)", line):
            problems.append(f"{prefix}line {number} has exclamation prose")
    lowered = prose.lower()
    for word in sorted({w for w in WORD.findall(lowered) if hashlib.sha256(w.encode()).hexdigest() in NON_INCLUSIVE_DIGESTS}):
        problems.append(f"{prefix}uses the non-inclusive term {word!r}")
    for phrase, advice in FORBIDDEN_PHRASES.items():
        if re.search(rf"\b{re.escape(phrase)}\b", lowered):
            problems.append(f"{prefix}uses {phrase!r}: {advice}")
    if ORG_IN_PROSE.search(prose):
        problems.append(f"{prefix}uses 'org' in prose: write 'organization' (or 'organization id' for o-...)")
    return problems
