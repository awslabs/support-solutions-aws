# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Table-driven redaction for free text that may end up in an audit record.

Rules run in order. Credentials come before emails and account ids so that a
secret that happens to contain digits or an @ sign is replaced as a whole.
"""

import re
from typing import List, NamedTuple, Pattern


class Rule(NamedTuple):
    name: str
    pattern: Pattern[str]
    replacement: str


_KEYED_SECRET_NAMES = r'(?:aws[_-]?secret[_-]?access[_-]?key|secret[_-]?access[_-]?key|secret[_-]?key|client[_-]?secret|api[_-]?key|access[_-]?token|auth[_-]?token|token|secret)'  # nosec B105 - key-name pattern, not a credential
_BASE64_CHARS = r'[A-Za-z0-9/+=]'

RULES: List[Rule] = [
    Rule('aws_access_key_id',
         re.compile(r'\b(?:AKIA|ASIA|AGPA|AIDA|AIPA|ANPA|ANVA|AROA)[A-Z0-9]{16}\b'),
         '[REDACTED_AWS_KEY]'),
    Rule('jwt',
         re.compile(r'\beyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]*'),
         '[REDACTED_JWT]'),
    Rule('bearer_token',
         re.compile(r'\b(bearer)\s+[A-Za-z0-9._~+/=-]{8,}', re.IGNORECASE),
         r'\1 [REDACTED_TOKEN]'),
    Rule('keyed_secret',
         re.compile(rf'\b({_KEYED_SECRET_NAMES})\b(\s*[:=]\s*)["\']?[^\s"\',;]+["\']?', re.IGNORECASE),
         r'\1\2[REDACTED_SECRET]'),
    Rule('password',
         re.compile(r'\b(password|passwd|pwd|passphrase)\b(\s*[:=]\s*|\s+is\s+)["\']?[^\s"\',;]+["\']?', re.IGNORECASE),
         r'\1\2[REDACTED_PASSWORD]'),
    # A 40-character base64 token with mixed case and a digit looks like an AWS secret access key;
    # requiring all three keeps hex digests and plain words out.
    Rule('aws_secret_access_key',
         re.compile(rf'(?<!{_BASE64_CHARS})(?=[A-Za-z0-9/+=]*[A-Z])(?=[A-Za-z0-9/+=]*[a-z])(?=[A-Za-z0-9/+=]*\d)'
                    rf'{_BASE64_CHARS}{{40}}(?!{_BASE64_CHARS})'),
         '[REDACTED_SECRET]'),
    Rule('email',
         re.compile(r'[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}'),
         '[REDACTED_EMAIL]'),
    Rule('account_id',
         re.compile(r'(?<!\d)(?:\d{12}|\d{4}-\d{4}-\d{4})(?!\d)'),
         '[REDACTED_ACCOUNT_ID]'),
]

# Text longer than this is cut before the rules run so a hostile input cannot make them slow.
_MAX_INPUT_CHARS = 4096


def redact(text: str) -> str:
    """Return text with credentials, emails and account ids replaced by markers."""
    redacted = text[:_MAX_INPUT_CHARS]
    for rule in RULES:
        redacted = rule.pattern.sub(rule.replacement, redacted)
    return redacted
