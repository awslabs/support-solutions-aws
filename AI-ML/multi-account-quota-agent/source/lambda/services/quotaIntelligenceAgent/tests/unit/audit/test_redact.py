# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

import base64
import json

import pytest

from src.audit.redact import redact


def _base64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b'=').decode('ascii')


# A made-up JWT-shaped token (header.payload.signature), built at run time from its three parts so that no JWT-shaped
# literal exists in the file. The signature is the plain text "signature", not the result of signing anything.
MADE_UP_JWT = '.'.join([
    _base64url(json.dumps({'alg': 'HS256'}, separators=(',', ':')).encode('ascii')),
    _base64url(json.dumps({'sub': '1234'}, separators=(',', ':')).encode('ascii')),
    _base64url(b'signature'),
])


@pytest.mark.parametrize('text,leaked', [
    ('key AKIAIOSFODNN7EXAMPLE used', 'AKIAIOSFODNN7EXAMPLE'),  # pragma: allowlist secret  # gitleaks:allow
    ('temp ASIAIOSFODNN7EXAMPLE', 'ASIAIOSFODNN7EXAMPLE'),  # pragma: allowlist secret  # gitleaks:allow
    ('aws_secret_access_key=wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY', 'wJalrXUtnFEMI'),  # pragma: allowlist secret  # gitleaks:allow
    ('wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY alone', 'wJalrXUtnFEMI'),  # pragma: allowlist secret  # gitleaks:allow
    ('password: hunter2hunter2', 'hunter2hunter2'),
    ('the password is Sup3rSecret!', 'Sup3rSecret'),
    ('Authorization: Bearer abcdefgh12345678', 'abcdefgh12345678'),
    ('token ' + MADE_UP_JWT, 'eyJhbGci'),
    ('mail me at jane.doe+quota@example.co.uk please', 'jane.doe'),
    ('account 123456789012 is full', '123456789012'),
    ('account 1234-5678-9012 is full', '1234-5678-9012'),
])
def test_sensitive_text_is_replaced(text, leaked):
    assert leaked not in redact(text)


def test_marker_names_the_kind_of_value():
    out = redact('mail a@b.io acct 123456789012 key AKIAIOSFODNN7EXAMPLE')  # pragma: allowlist secret  # gitleaks:allow
    assert '[REDACTED_EMAIL]' in out
    assert '[REDACTED_ACCOUNT_ID]' in out
    assert '[REDACTED_AWS_KEY]' in out


@pytest.mark.parametrize('text', [
    'How close is ec2 L-1216C47A to its limit in us-east-1?',
    'limit 1234567890123 is 13 digits',
    'sha ' + 'a' * 40,
    'plain words only',
])
def test_ordinary_text_is_untouched(text):
    assert redact(text) == text


def test_input_is_cut_before_rules_run():
    assert len(redact('x' * 10_000)) == 4096


def test_empty_string():
    assert redact('') == ''
