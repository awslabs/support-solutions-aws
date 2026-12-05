# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Lambda entry point: builds the request context and dispatches to the route handlers.

Every API response, including those generated for errors, carries the CORS headers
and X-Correlation-Id, so a browser never sees an opaque failure and every user-visible
error can be traced through the logs and the audit table.
"""

import json
import os
import re
from typing import Any, Callable, Dict, Optional, Tuple

# opentelemetry (pulled in by Strands) fails to find its context on Python 3.12 inside Lambda.
os.environ.setdefault('OTEL_PYTHON_CONTEXT', 'contextvars_context')
try:
    import opentelemetry.context
    _original_load = opentelemetry.context._load_runtime_context

    def _patched_load():
        try:
            return _original_load()
        except StopIteration:
            from opentelemetry.context.contextvars_context import ContextVarsRuntimeContext
            return ContextVarsRuntimeContext()

    opentelemetry.context._load_runtime_context = _patched_load
except Exception:  # noqa: BLE001 - opentelemetry is optional
    pass

from agent import model_probe
from api import admin, chat, model_settings, orgs, pipeline, proactive, workloads
from api.common import audit
from api.http import ApiError, check_body_depth, check_body_size, error_response, response
from context import (ANONYMOUS_SUB, RequestContext, reset_current_context,
                     set_current_context)
from observability import emit_metric, get_logger
from validation.validators import ValidationError

logger = get_logger(__name__)

RouteHandler = Callable[[RequestContext, Dict[str, Any], Dict[str, str], Any], Tuple[int, Optional[Dict[str, Any]]]]

_ROUTES: Tuple[Tuple[str, 're.Pattern[str]', RouteHandler], ...] = tuple(
    (method, re.compile(pattern), handler) for method, pattern, handler in (
        ('POST', r'/query$', chat.query),
        ('DELETE', r'/session/(?P<session_id>[^/]+)$', chat.clear_session),
        ('POST', r'/pipeline$', pipeline.start),
        ('GET', r'/pipeline/status$', pipeline.status),
        ('GET', r'/pipeline/runs$', pipeline.runs),
        ('GET', r'/audit/events$', pipeline.audit_events),
        ('GET', r'/accounts$', admin.list_accounts),
        ('PUT', r'/accounts/(?P<account_id>[^/]+)$', admin.put_account),
        ('POST', r'/accounts/(?P<account_id>[^/]+)/verify$', admin.verify_account),
        ('DELETE', r'/accounts/(?P<account_id>[^/]+)$', admin.delete_account),
        ('GET', r'/plugins$', admin.list_plugins),
        ('GET', r'/catalog$', admin.get_catalog),
        ('POST', r'/fleet/scan$', admin.scan_fleet),
        # Model settings, organizations and workloads, in the order of the route table of the API.
        ('GET', r'/model$', model_settings.get_model),
        ('GET', r'/accounts/summary$', admin.accounts_summary),
        ('POST', r'/accounts/resolve$', admin.resolve_accounts),
        ('GET', r'/organizations$', orgs.list_organizations),
        ('GET', r'/organizations/(?P<org_id>[^/]+)$', orgs.get_organization),
        ('PUT', r'/organizations/(?P<org_id>[^/]+)$', orgs.put_organization),
        ('DELETE', r'/organizations/(?P<org_id>[^/]+)$', orgs.delete_organization),
        ('GET', r'/organizations/(?P<org_id>[^/]+)/ous$', orgs.list_ous),
        ('POST', r'/organizations/(?P<org_id>[^/]+)/sync$', orgs.start_sync),
        ('POST', r'/organizations/(?P<org_id>[^/]+)/verify$', orgs.verify_organization),
        ('GET', r'/workloads$', workloads.list_workloads),
        ('POST', r'/workloads$', workloads.create_workload),
        ('PUT', r'/workloads/(?P<workload_id>[^/]+)$', workloads.update_workload),
        ('DELETE', r'/workloads/(?P<workload_id>[^/]+)$', workloads.delete_workload),
        ('GET', r'/workloads/(?P<workload_id>[^/]+)/dashboard$', workloads.dashboard),
    )
)


def handler(event: Dict[str, Any], context: Any) -> Dict[str, Any]:
    """Dispatch on trigger type: Slack, API Gateway, EventBridge or a direct invoke."""
    emit_metric('LambdaInvocation', 1, 'Count')
    if isinstance(event, dict) and event.get('multi_account_quota_agent_action') == 'model_probe' and 'httpMethod' not in event:
        return model_probe.handle(event, context)       # direct invoke only (IAM): one tiny tool-using call
    if _is_slack_event(event):
        return _handle_slack(event, context)
    if 'httpMethod' in event:
        return _handle_api(event, context)
    if 'quota-monitor' in str(event.get('source', '')):    # the source name that the sender of an alert sets
        return _handle_eventbridge(event, context)
    if 'message' in event:
        return _handle_direct(event, context)
    logger.warning('Unknown event type')
    return {'statusCode': 400, 'body': json.dumps({'error': 'Unknown event type'})}


def _handle_api(event: Dict[str, Any], context: Any) -> Dict[str, Any]:
    origin = _header(event, 'origin')
    try:
        ctx = RequestContext.from_apigw_event(event, context)
    except Exception:  # noqa: BLE001 - whatever the event looked like, the answer still carries CORS and a trace id
        logger.exception('Could not read the request')
        fallback = RequestContext.system(getattr(context, 'aws_request_id', ''))
        return response(400, {'error': 'invalid_request', 'message': 'The request could not be read'}, fallback, origin)
    token = set_current_context(ctx)
    try:
        return _dispatch(ctx, event, context, origin)
    except ApiError as exc:
        return error_response(exc, ctx, origin)
    except Exception:  # noqa: BLE001 - last resort: still answer with CORS and the trace id
        logger.exception('Unhandled error')
        return response(500, {'error': 'internal_error', 'message': 'Internal server error'}, ctx, origin)
    finally:
        reset_current_context(token)


def _dispatch(ctx: RequestContext, event: Dict[str, Any], context: Any, origin: Optional[str]) -> Dict[str, Any]:
    if ctx.method == 'OPTIONS':
        return response(204, None, ctx, origin)
    if ctx.path.rstrip('/').endswith('/health') and ctx.method == 'GET':
        return response(200, {'status': 'healthy'}, ctx, origin)

    route, params, path_known = _resolve(ctx.method, ctx.path)
    if route is None:
        if path_known:
            raise ApiError(405, 'method_not_allowed', f'{ctx.method} is not supported on this path')
        raise ApiError(404, 'not_found', 'Unknown route')
    if ctx.actor.sub == ANONYMOUS_SUB:
        audit(ctx, 'auth.denied', 'denied', details={'reason': 'no_identity'})
        raise ApiError(401, 'unauthorized', 'Authentication required')

    check_body_size(event)       # after the identity check, before any route reads the body: 413 for a body above the cap
    check_body_depth(event)      # 400 for a body nested so deeply that the JSON reader would give up
    status, body = route(ctx, event, params, context)
    return response(status, body, ctx, origin)


def _resolve(method: str, path: str) -> Tuple[Optional[RouteHandler], Dict[str, str], bool]:
    """(handler, path parameters, whether any method matches the path)."""
    normalized = path.rstrip('/')
    path_known = False
    for route_method, pattern, route_handler in _ROUTES:
        match = pattern.search(normalized)
        if not match:
            continue
        path_known = True
        if route_method == method:
            return route_handler, match.groupdict(), True
    return None, {}, path_known


def _handle_eventbridge(event: Dict[str, Any], context: Any) -> Dict[str, Any]:
    ctx = RequestContext.from_eventbridge(event, context)
    token = set_current_context(ctx)
    try:
        return proactive.handle_event(ctx, event)
    except Exception:  # noqa: BLE001 - EventBridge retries on error; the log carries the details
        logger.exception('EventBridge handling failed')
        return {'statusCode': 500, 'body': json.dumps({'error': 'Failed to process event'})}
    finally:
        reset_current_context(token)


def _handle_direct(event: Dict[str, Any], context: Any) -> Dict[str, Any]:
    """Direct Lambda invoke (IAM-authenticated): same chat path, system identity, no daily cap."""
    ctx = RequestContext.system(getattr(context, 'aws_request_id', ''))
    token = set_current_context(ctx)
    try:
        message = chat.validate_message(event.get('message', ''))
        turn = chat.run_chat_turn(ctx, message, (), ())
        return {'statusCode': 200, 'response': turn.message, 'session_id': ctx.session_id,
                'correlation_id': ctx.correlation_id, 'usage': turn.usage}
    except ValidationError as exc:
        return {'statusCode': 400, 'error': str(exc), 'correlation_id': ctx.correlation_id}
    except ApiError as exc:
        return {'statusCode': exc.status, 'error': exc.message, 'correlation_id': ctx.correlation_id}
    except Exception:  # noqa: BLE001 - reported with the correlation id
        logger.exception('Direct invoke failed')
        return {'statusCode': 500, 'error': 'Failed to process request', 'correlation_id': ctx.correlation_id}
    finally:
        reset_current_context(token)


def _handle_slack(event: Dict[str, Any], context: Any) -> Dict[str, Any]:
    try:
        from api.slack import slack_integration
        integration = slack_integration()
        if integration is None:
            return {'statusCode': 500, 'body': json.dumps({'error': 'Slack integration not configured'})}
        result = integration.handle_lambda_event(event, context)
        emit_metric('SlackEvent', 1, 'Count')
        return result
    except Exception:  # noqa: BLE001 - Slack retries on failure; details stay in the logs
        logger.exception('Slack event failed')
        return {'statusCode': 500, 'body': json.dumps({'error': 'Failed to process Slack event'})}


def _is_slack_event(event: Dict[str, Any]) -> bool:
    return any('slack-signature' in str(key or '').lower() for key in (event.get('headers') or {}))


def _header(event: Dict[str, Any], name: str) -> Optional[str]:
    for key, value in (event.get('headers') or {}).items():
        if str(key).lower() == name:
            return value
    return None
