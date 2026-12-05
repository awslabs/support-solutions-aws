# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Request context: who is calling, which request this is, and the correlation id.

One RequestContext is built per invocation and published through a contextvar so
that tools, the pipeline and the audit writer can read it without it being passed
through every call. contextvars (not a module global) keep it correct when Strands
runs tools on worker threads that were started from the request thread.
"""

import contextvars
import hashlib
import json
import os
import re
import time
import uuid
from dataclasses import dataclass
from typing import Any, Dict, Mapping, Optional, Tuple

from bodylimits import MAX_REQUEST_BODY_BYTES, exceeds_depth

_CORRELATION_RE = re.compile(r'^[A-Za-z0-9-]{8,64}$')
_SESSION_RE = re.compile(r'^[A-Za-z0-9-]{8,100}$')
_GROUP_SPLIT_RE = re.compile(r'[,\s]+')

ANONYMOUS_SUB = 'anonymous'
EVENTBRIDGE_SUB = 'system:eventbridge'
UNKNOWN_SUB = 'system:unknown'


@dataclass(frozen=True)
class Actor:
    sub: str
    username: str
    email: str
    groups: Tuple[str, ...]
    source_ip: str
    user_agent_hash: str


@dataclass(frozen=True)
class RequestContext:
    correlation_id: str
    request_id: str
    actor: Actor
    method: str
    path: str
    session_id: str
    started_at: float
    account_id: str  # always empty: a tool takes the account it reads as an argument
    region: str
    # The accounts the user selected for this chat turn, already resolved (IDs, `self` for the hub); empty when none was
    # selected. A tool that fans out over accounts and gets no list uses these, and every account the user may use otherwise.
    selected_accounts: Tuple[str, ...] = ()

    @classmethod
    def from_apigw_event(cls, event: Dict[str, Any], lambda_context: Any) -> 'RequestContext':
        headers = _lower_keys(event.get('headers'))
        request_context = event.get('requestContext') or {}
        identity = request_context.get('identity') or {}
        claims = (request_context.get('authorizer') or {}).get('claims') or {}

        sub = str(claims.get('sub') or '') or ANONYMOUS_SUB
        actor = Actor(
            sub=sub,
            username=str(claims.get('cognito:username') or ''),
            email=str(claims.get('email') or ''),
            groups=_normalize_groups(claims.get('cognito:groups')),
            source_ip=str(identity.get('sourceIp') or ''),
            user_agent_hash=_hash_user_agent(headers.get('user-agent') or identity.get('userAgent') or ''),
        )
        return cls(
            correlation_id=_valid_or_new(headers.get('x-correlation-id'), _CORRELATION_RE),
            request_id=_request_id(lambda_context),
            actor=actor,
            method=str(event.get('httpMethod') or ''),
            path=str(event.get('path') or ''),
            session_id=_valid_or_new(_requested_session_id(event), _SESSION_RE),
            started_at=time.time(),
            account_id='',
            region=os.environ.get('AWS_REGION', ''),
        )

    @classmethod
    def from_eventbridge(cls, event: Dict[str, Any], lambda_context: Any) -> 'RequestContext':
        # The EventBridge event id is a UUID, so reusing it ties the audit trail
        # to the originating event and to any retry of the same event.
        return cls(
            correlation_id=_valid_or_new(event.get('id'), _CORRELATION_RE),
            request_id=_request_id(lambda_context),
            actor=Actor(sub=EVENTBRIDGE_SUB, username='eventbridge', email='', groups=(),
                        source_ip='', user_agent_hash=''),
            method='EVENT',
            path=str(event.get('detail-type') or ''),
            session_id=str(uuid.uuid4()),
            started_at=time.time(),
            account_id='',
            region=os.environ.get('AWS_REGION', ''),
        )

    @classmethod
    def from_slack(cls, slack_user_id: str, lambda_context: Any = None) -> 'RequestContext':
        """Context for a Slack message. Slack has no Cognito identity, so the Slack user id is the actor and
        gets no group membership: Slack users can chat and read, never approve."""
        return cls(
            correlation_id=str(uuid.uuid4()),
            request_id=_request_id(lambda_context),
            actor=Actor(sub=f'slack:{slack_user_id}', username=slack_user_id, email='', groups=(),
                        source_ip='', user_agent_hash=''),
            method='SLACK',
            path='',
            session_id=str(uuid.uuid4()),
            started_at=time.time(),
            account_id='',
            region=os.environ.get('AWS_REGION', ''),
        )

    @classmethod
    def system(cls, request_id: str = '') -> 'RequestContext':
        """Context for code that runs outside a request (scripts, direct invokes)."""
        return cls(
            correlation_id=str(uuid.uuid4()),
            request_id=request_id,
            actor=Actor(sub=UNKNOWN_SUB, username='', email='', groups=(), source_ip='', user_agent_hash=''),
            method='',
            path='',
            session_id=str(uuid.uuid4()),
            started_at=time.time(),
            account_id='',
            region=os.environ.get('AWS_REGION', ''),
        )


_CURRENT: contextvars.ContextVar[Optional[RequestContext]] = contextvars.ContextVar(
    'multi_account_quota_agent_request_context', default=None)


def set_current_context(ctx: RequestContext) -> contextvars.Token:
    return _CURRENT.set(ctx)


def get_current_context() -> Optional[RequestContext]:
    return _CURRENT.get()


def reset_current_context(token: contextvars.Token) -> None:
    _CURRENT.reset(token)


def _lower_keys(headers: Optional[Mapping[str, Any]]) -> Dict[str, str]:
    return {str(k).lower(): str(v) for k, v in (headers or {}).items() if v is not None}


def _valid_or_new(candidate: Optional[str], pattern: 're.Pattern[str]') -> str:
    if isinstance(candidate, str) and pattern.match(candidate):
        return candidate
    return str(uuid.uuid4())


def _request_id(lambda_context: Any) -> str:
    return str(getattr(lambda_context, 'aws_request_id', '') or '')


def _hash_user_agent(user_agent: str) -> str:
    if not user_agent:
        return ''
    return hashlib.sha256(user_agent.encode('utf-8')).hexdigest()[:16]


def _normalize_groups(raw: Any) -> Tuple[str, ...]:
    """Cognito group claims arrive as a list, a comma list or '[a b]' depending on the authorizer."""
    if not raw:
        return ()
    if isinstance(raw, (list, tuple)):
        items = [str(g) for g in raw]
    else:
        items = _GROUP_SPLIT_RE.split(str(raw).strip().strip('[]'))
    return tuple(g for g in items if g)


def _requested_session_id(event: Dict[str, Any]) -> Optional[str]:
    path_params = event.get('pathParameters') or {}
    if path_params.get('session_id'):
        return str(path_params['session_id'])
    raw_body = event.get('body')
    # The context is built before the identity and the size of the request are judged, so a body that the API will refuse
    # is not parsed here: a body above the cap, or nested so deeply that the JSON reader gives up, has no session id.
    if not raw_body or not isinstance(raw_body, (str, bytes, bytearray)):
        return None
    if len(raw_body) > MAX_REQUEST_BODY_BYTES or exceeds_depth(raw_body):
        return None
    try:
        body = json.loads(raw_body)
    except (TypeError, ValueError, RecursionError):
        return None
    session_id = body.get('session_id') if isinstance(body, dict) else None
    return session_id if isinstance(session_id, str) else None
