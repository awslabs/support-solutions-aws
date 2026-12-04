# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""HTTP response helpers: every response carries the correlation id and CORS headers."""

import json
import logging
import os
from typing import Any, Dict, List, Optional

from bodylimits import MAX_JSON_DEPTH, MAX_REQUEST_BODY_BYTES, exceeds_depth  # noqa: F401 - re-exported
from context import RequestContext

logger = logging.getLogger(__name__)

ALLOWED_METHODS = 'GET,POST,PUT,DELETE,OPTIONS'

ALLOWED_HEADERS = 'Content-Type,Authorization,X-Correlation-Id'


class ApiError(Exception):
    """An error the caller should see: HTTP status, stable error code and a safe message."""

    def __init__(self, status: int, error: str, message: str, headers: Optional[Dict[str, str]] = None, **extra: Any):
        super().__init__(message)
        self.status = status
        self.error = error
        self.message = message
        self.headers = headers or {}
        self.extra = extra


def allowed_origins() -> List[str]:
    """Origins from CORS_ALLOWED_ORIGINS. A wildcard is ignored: the API is credentialed."""
    origins = [o.strip() for o in os.environ.get('CORS_ALLOWED_ORIGINS', '').split(',') if o.strip()]
    if '*' in origins:
        logger.warning('Ignoring "*" in CORS_ALLOWED_ORIGINS; list the exact origins')
        origins = [o for o in origins if o != '*']
    return origins


def cors_headers(request_origin: Optional[str]) -> Dict[str, str]:
    """CORS headers for one request. Access-Control-Allow-Origin is set only when the request's Origin is allow-listed.

    A request without an Origin header (a server to server call, a Slack event) and a request from any other origin get
    no Access-Control-Allow-Origin, so a browser page on another origin cannot read the response.
    """
    origins = allowed_origins()
    headers = {
        'Access-Control-Allow-Methods': ALLOWED_METHODS,
        'Access-Control-Allow-Headers': ALLOWED_HEADERS,
        'Access-Control-Expose-Headers': 'X-Correlation-Id',
        'Vary': 'Origin',
    }
    if request_origin and request_origin in origins:
        headers['Access-Control-Allow-Origin'] = request_origin
    return headers


def response(status: int, body: Optional[Dict[str, Any]], ctx: RequestContext, origin: Optional[str],
             extra_headers: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    headers = {
        'Content-Type': 'application/json',
        'X-Correlation-Id': ctx.correlation_id,
        **cors_headers(origin),
        **(extra_headers or {}),
    }
    if body is None:
        return {'statusCode': status, 'headers': headers, 'body': ''}
    return {
        'statusCode': status,
        'headers': headers,
        # A body that carries its own correlation_id (a stored pipeline run) keeps it; the header has this request's.
        'body': json.dumps({'correlation_id': ctx.correlation_id, **body}, default=str),
    }


def error_response(err: ApiError, ctx: RequestContext, origin: Optional[str]) -> Dict[str, Any]:
    return response(err.status, {'error': err.error, 'message': err.message, **err.extra}, ctx, origin, err.headers)


def check_body_size(event: Dict[str, Any]) -> None:
    """Refuse a request body above MAX_REQUEST_BODY_BYTES (UTF-8 bytes, as API Gateway counts them) with 413 request_too_large."""
    raw = event.get('body')
    if not raw:
        return
    size = len(raw) if isinstance(raw, (bytes, bytearray)) else len(str(raw).encode('utf-8'))
    if size > MAX_REQUEST_BODY_BYTES:
        raise ApiError(413, 'request_too_large',
                       f'The request body must not be larger than {MAX_REQUEST_BODY_BYTES // 1024} KiB',
                       max_bytes=MAX_REQUEST_BODY_BYTES)


def check_body_depth(event: Dict[str, Any]) -> None:
    """Refuse a request body that nests deeper than MAX_JSON_DEPTH with 400 invalid_json, before anything parses it."""
    raw = event.get('body')
    if raw and isinstance(raw, (str, bytes, bytearray)) and exceeds_depth(raw):
        raise ApiError(400, 'invalid_json', f'Request body must not be nested more than {MAX_JSON_DEPTH} levels deep')


def json_body(event: Dict[str, Any]) -> Dict[str, Any]:
    check_body_size(event)
    check_body_depth(event)
    raw = event.get('body')
    if not raw:
        return {}
    try:
        body = json.loads(raw)
    except (TypeError, ValueError, RecursionError) as exc:
        raise ApiError(400, 'invalid_json', 'Request body must be valid JSON') from exc
    if not isinstance(body, dict):
        raise ApiError(400, 'invalid_json', 'Request body must be a JSON object')
    return body
