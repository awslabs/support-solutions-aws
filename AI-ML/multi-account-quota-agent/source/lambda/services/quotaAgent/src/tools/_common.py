# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Helpers shared by the quota tools: factory access, error shaping, parsing, fan-out."""

import contextvars
import functools
import json
import re
import time
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

from accounts.factory import get_client_factory
from accounts.models import AccountAccessError, AccountView
from numeric import to_float  # noqa: F401  (re-exported for the tools)

SERVICE_CODE_RE = re.compile(r'^[A-Za-z0-9._-]{1,64}\Z')
QUOTA_CODE_RE = re.compile(r'^[A-Za-z0-9._-]{1,64}\Z')


def dumps(payload: Any) -> str:
    """Compact JSON: the model pays for every token of tool output."""
    return json.dumps(payload, separators=(',', ':'), default=str)


def error_json(error: str, message: str, **extra: Any) -> str:
    return dumps({'error': error, 'message': message, **extra})


def account_error_json(exc: AccountAccessError) -> str:
    return dumps({'status': 'ACCOUNT_ACCESS_ERROR', 'account_id': exc.account_id, 'reason': exc.reason})


def account_guard(func: Callable) -> Callable:
    """Turn AccountAccessError into the compact error JSON the model is told to expect."""
    @functools.wraps(func)
    def wrapper(*args, **kwargs):
        try:
            return func(*args, **kwargs)
        except AccountAccessError as exc:
            return account_error_json(exc)
    return wrapper


def severity(pct: float) -> str:
    return 'ERROR' if pct >= 90 else ('WARN' if pct >= 80 else 'WATCH')


def valid_codes(service_code: str = '', quota_code: str = '') -> Optional[str]:
    """Error JSON when a model-supplied code is malformed, else None."""
    if service_code and not SERVICE_CODE_RE.match(service_code):
        return error_json('invalid_service_code', 'service_code must be a Service Quotas service code such as ec2.')
    if quota_code and not QUOTA_CODE_RE.match(quota_code):
        return error_json('invalid_quota_code', 'quota_code must look like L-1216C47A.')
    return None


def target(account_id: str = '', region: str = '') -> Tuple[AccountView, str]:
    """Authorize account/region for the current caller without creating a client."""
    return get_client_factory().resolve(account_id, region)


def client(service: str, account_id: str = '', region: str = ''):
    return get_client_factory().client(service, account_id=account_id, region=region)


def account_label(view: AccountView) -> Dict[str, str]:
    return {'account_id': view.account_id, 'account_alias': view.alias}


def run_parallel(fn: Callable[[Any], Any], items: Iterable[Any], *, max_workers: int = 8,
                 deadline: Optional[float] = None) -> List[Tuple[Any, Any, Optional[BaseException]]]:
    """Run fn(item) on worker threads, keeping the caller's context (actor, correlation id).

    Returns (item, value, error) in input order. `deadline` is a time.monotonic() value; work not
    finished by then is reported as a TimeoutError and its thread is abandoned.
    """
    items = list(items)
    if not items:
        return []
    executor = ThreadPoolExecutor(max_workers=max(1, min(max_workers, len(items))))
    futures = [(item, executor.submit(contextvars.copy_context().run, fn, item)) for item in items]
    results: List[Tuple[Any, Any, Optional[BaseException]]] = []
    for item, future in futures:
        remaining = None if deadline is None else max(0.0, deadline - time.monotonic())
        try:
            results.append((item, future.result(timeout=remaining), None))
        except FutureTimeout:
            results.append((item, None, TimeoutError('time budget exceeded')))
        except Exception as exc:  # one failed unit must not hide the others
            results.append((item, None, exc))
    executor.shutdown(wait=False, cancel_futures=True)
    return results


def error_entry(exc: BaseException, **context: Any) -> Dict[str, Any]:
    if isinstance(exc, AccountAccessError):
        return {**context, 'error_type': 'AccountAccessError', 'message': exc.reason}
    return {**context, 'error_type': type(exc).__name__, 'message': str(exc)[:200]}
