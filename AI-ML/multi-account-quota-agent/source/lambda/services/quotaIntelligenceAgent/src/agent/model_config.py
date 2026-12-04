# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Model configuration: the ids come from the environment as configured, and nothing is substituted.

The stack parameters ModelId and ProactiveModelId arrive as MODEL_ID and PROACTIVE_MODEL_ID. There is no allowlist,
no built-in default and no parameter-store indirection: an unset or malformed id raises ModelConfigError, so a
missing id can never become a different model than the one the operator chose.
"""

import os
from typing import Any

MODEL_ID_MAX_CHARS = 2048


class ModelConfigError(Exception):
    """The configured model id is missing or malformed. `reason` is `not_configured` or `invalid_model_id`.

    Deliberately not a ValueError, so no handler treats it as a validation problem with the user's input."""

    def __init__(self, reason: str, message: str = ''):
        self.reason = reason
        super().__init__(message or _DEFAULT_MESSAGES.get(reason, reason))


_DEFAULT_MESSAGES = {
    'not_configured': 'No model is configured. Set the ModelId stack parameter.',
    'invalid_model_id': 'The configured model id is not valid.',
}


class GuardrailConfigError(ValueError):
    """A guardrail is configured without a published version."""


def normalize_model_id(raw: Any) -> str:
    """The model id as configured: surrounding whitespace stripped, nothing else changed.

    Empty or missing is `not_configured`. An id longer than MODEL_ID_MAX_CHARS, or one that holds a space, a control
    character or DEL, is `invalid_model_id`. Nothing else is rejected: whether Amazon Bedrock offers the model is its
    answer to give, and its error is classified (errors.bedrock) and shown."""
    if raw is None:
        raise ModelConfigError('not_configured')
    if not isinstance(raw, str):
        raise ModelConfigError('invalid_model_id')
    value = raw.strip()
    if not value:
        raise ModelConfigError('not_configured')
    if len(value) > MODEL_ID_MAX_CHARS or any(ord(char) <= 0x20 or char == '\x7f' for char in value):
        raise ModelConfigError('invalid_model_id')
    return value


def chat_model_id_from_env() -> str:
    """The chat model id (MODEL_ID)."""
    return normalize_model_id(os.environ.get('MODEL_ID'))


def scan_model_id_from_env() -> str:
    """The id for the fleet scan summary and event analyses: PROACTIVE_MODEL_ID when it is set, otherwise MODEL_ID.

    A PROACTIVE_MODEL_ID that is set but malformed is an error, never a silent fall back to the chat model."""
    explicit = os.environ.get('PROACTIVE_MODEL_ID', '').strip()
    if explicit:
        return normalize_model_id(explicit)
    return chat_model_id_from_env()


def guardrail_settings() -> dict:
    """BedrockModel guardrail arguments from the environment, or {} when no guardrail is configured.

    The version must be set explicitly (the stack publishes an immutable one). Falling back to DRAFT would
    silently run a different, mutable policy than the one that was reviewed.
    """
    guardrail_id = os.environ.get('BEDROCK_GUARDRAIL_ID', '').strip()
    if not guardrail_id:
        return {}
    version = os.environ.get('BEDROCK_GUARDRAIL_VERSION', '').strip()
    if not version or version.upper() == 'DRAFT':
        raise GuardrailConfigError(
            'BEDROCK_GUARDRAIL_VERSION must name a published guardrail version when BEDROCK_GUARDRAIL_ID is set')
    return {'guardrail_id': guardrail_id, 'guardrail_version': version}
