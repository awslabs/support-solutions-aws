# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Structured JSON logging that carries the request identity.

Emits compact JSON that CloudWatch Logs Insights parses natively and avoids the
aws-lambda-powertools dependency. Every line carries the correlation id, request
id and actor of the request being served, read from the current RequestContext,
so a user-visible trace id can be followed through the logs and the audit table.
Prompts and model answers are never logged here; callers must not pass them.
"""

import json
import logging
import os
import sys
from datetime import datetime, timezone

from context import get_current_context

_RESERVED_ATTRIBUTES = frozenset({
    'name', 'msg', 'args', 'levelname', 'levelno', 'pathname', 'filename', 'module', 'exc_info',
    'exc_text', 'stack_info', 'lineno', 'funcName', 'created', 'msecs', 'relativeCreated', 'thread',
    'threadName', 'processName', 'process', 'message', 'asctime', 'taskName',
})
_MAX_LINE_CHARS = 32000
_QUIET_LIBRARIES = ('strands', 'botocore', 'urllib3')


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload = {
            'level': record.levelname,
            'logger': record.name,
            'message': record.getMessage(),
            'time': datetime.fromtimestamp(record.created, tz=timezone.utc).isoformat(timespec='milliseconds'),
        }
        ctx = get_current_context()
        if ctx is not None:
            payload['correlation_id'] = ctx.correlation_id
            payload['request_id'] = ctx.request_id
            payload['actor_sub'] = ctx.actor.sub
        if record.exc_info:
            payload['exception'] = self.formatException(record.exc_info)
        for key, value in record.__dict__.items():
            if key not in _RESERVED_ATTRIBUTES:
                payload[key] = _serializable(value)
        return json.dumps(payload, default=str)[:_MAX_LINE_CHARS]


def _serializable(value):
    try:
        json.dumps(value, default=str)
        return value
    except TypeError:
        return str(value)[:500]


_configured = False


def get_logger(name: str = 'multi-account-quota-agent') -> logging.Logger:
    """Return a logger, configuring JSON output on the root logger on first use."""
    global _configured
    if not _configured:
        handler = logging.StreamHandler(sys.stdout)
        handler.setFormatter(JsonFormatter())
        root = logging.getLogger()
        # Lambda pre-installs a plain-text handler; replace it to avoid double output.
        root.handlers = [handler]
        level = os.environ.get('LOG_LEVEL', 'INFO').upper()
        root.setLevel(level)
        # Library loggers can include request payloads at DEBUG/INFO, so they stay at
        # WARNING unless the operator explicitly asks for DEBUG.
        library_level = logging.DEBUG if level == 'DEBUG' else logging.WARNING
        for library in _QUIET_LIBRARIES:
            logging.getLogger(library).setLevel(library_level)
        _configured = True
    return logging.getLogger(name)
