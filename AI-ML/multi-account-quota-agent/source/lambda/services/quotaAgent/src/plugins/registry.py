# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Plug-in registry: loads plug-ins from QS_PLUGINS and keeps their failures contained.

QS_PLUGINS is a JSON list such as
  [{"id": "bedrock_usage"}, {"id": "slack_notifier", "enabled": false, "settings": {...}},
   {"id": "module:my_pkg.my_mod:MyPlugin"}]
A plug-in that cannot be imported, constructed or validated is reported by status()
and skipped. A plug-in that raises while serving a call is wrapped so that the
caller sees a neutral result and the error shows in status().
"""

import importlib
import json
import logging
import os
import re
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional

from .base import (KIND_NOTIFIER, KIND_TOOL, KIND_USAGE_PROVIDER, KINDS, Finding, NotifyResult,
                   UsageSample)

logger = logging.getLogger(__name__)

BUILTIN_IDS = ('bedrock_usage', 'trusted_advisor', 'sns_notifier', 'slack_notifier',
               'eventbridge_notifier')
HEALTH_TTL_SECONDS = 60.0
_MAX_ERROR_CHARS = 300
_BUILTIN_ID_RE = re.compile(r'^[a-z][a-z0-9_]*$')
_MODULE_PATH_RE = re.compile(r'^[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)*$')
_CLASS_NAME_RE = re.compile(r'^[A-Za-z_][A-Za-z0-9_]*$')
_REQUIRED_METHODS = {
    KIND_USAGE_PROVIDER: ('supports', 'get_usage'),
    KIND_TOOL: ('tools',),
    KIND_NOTIFIER: ('notify',),
}


def _describe(exc: BaseException) -> str:
    return f'{type(exc).__name__}: {exc}'[:_MAX_ERROR_CHARS]


@dataclass
class _Entry:
    spec: str
    enabled: bool
    settings: Dict[str, Any]
    plugin: Any = None
    load_error: str = ''
    health_error: str = ''
    health_checked_at: Optional[float] = None
    runtime_error: str = ''

    @property
    def plugin_id(self) -> str:
        return getattr(self.plugin, 'id', self.spec) if self.plugin is not None else self.spec

    @property
    def active(self) -> bool:
        return self.enabled and self.plugin is not None


class _GuardedUsageProvider:
    """Delegates to a usage provider and turns its exceptions into 'not supported' / 'no data'."""

    def __init__(self, entry: _Entry):
        self._entry = entry
        self.name = getattr(entry.plugin, 'name', entry.plugin_id)

    def supports(self, service_code: str, quota: dict) -> bool:
        try:
            result = bool(self._entry.plugin.supports(service_code, quota))
        except Exception as exc:  # noqa: BLE001 - third-party code must not break the caller
            self._fail(exc, 'supports')
            return False
        self._entry.runtime_error = ''
        return result

    def get_usage(self, factory: Any, *, account_id: str, region: str, service_code: str,
                  quota: dict) -> Optional[UsageSample]:
        try:
            sample = self._entry.plugin.get_usage(factory, account_id=account_id, region=region,
                                                  service_code=service_code, quota=quota)
        except Exception as exc:  # noqa: BLE001
            self._fail(exc, 'get_usage')
            return None
        self._entry.runtime_error = ''
        return sample

    def _fail(self, exc: Exception, operation: str) -> None:
        self._entry.runtime_error = _describe(exc)
        logger.warning('plug-in %s failed in %s: %s', self._entry.plugin_id, operation,
                       self._entry.runtime_error)


class _GuardedNotifier:
    """Delegates to a notifier and reports an exception as an undelivered result."""

    def __init__(self, entry: _Entry):
        self._entry = entry
        self.name = getattr(entry.plugin, 'name', entry.plugin_id)

    def notify(self, findings: List[Finding], summary: str) -> NotifyResult:
        try:
            result = self._entry.plugin.notify(findings, summary)
        except Exception as exc:  # noqa: BLE001
            self._entry.runtime_error = _describe(exc)
            logger.warning('plug-in %s failed in notify: %s', self._entry.plugin_id,
                           self._entry.runtime_error)
            return NotifyResult(notifier=self.name, delivered=False, detail=self._entry.runtime_error)
        if not isinstance(result, NotifyResult):
            self._entry.runtime_error = f'notify returned {type(result).__name__}, expected NotifyResult'
            return NotifyResult(notifier=self.name, delivered=False, detail=self._entry.runtime_error)
        self._entry.runtime_error = '' if result.delivered else self._entry.runtime_error
        return result


class PluginRegistry:
    def __init__(self, entries: List[_Entry], config_errors: Optional[List[str]] = None,
                 clock: Callable[[], float] = time.monotonic):
        self._entries = entries
        self._config_errors = config_errors or []
        self._clock = clock

    _shared: Optional['PluginRegistry'] = None
    _shared_lock = threading.Lock()

    @classmethod
    def shared(cls) -> 'PluginRegistry':
        """The process-wide registry built from the environment once, so every caller sees one set of plug-ins and one health state."""
        with cls._shared_lock:
            if cls._shared is None:
                cls._shared = cls.from_env()
            return cls._shared

    @classmethod
    def reset_shared(cls) -> None:
        with cls._shared_lock:
            cls._shared = None

    @classmethod
    def from_env(cls) -> 'PluginRegistry':
        raw = os.environ.get('QS_PLUGINS', '').strip()
        if not raw:
            return cls([])
        try:
            config = json.loads(raw)
        except json.JSONDecodeError as exc:
            return cls([], [f'QS_PLUGINS is not valid JSON: {exc.msg}'])
        return cls.from_config(config)

    @classmethod
    def from_config(cls, config: Any, clock: Callable[[], float] = time.monotonic) -> 'PluginRegistry':
        if not isinstance(config, list):
            return cls([], ['QS_PLUGINS must be a JSON list'], clock)
        entries: List[_Entry] = []
        errors: List[str] = []
        seen_ids = set()
        for index, item in enumerate(config):
            entry = cls._parse_entry(item, index, errors)
            if entry is None:
                continue
            if entry.enabled:
                cls._load(entry)
                if entry.plugin is not None:
                    if entry.plugin.id in seen_ids:
                        entry.plugin = None
                        entry.load_error = f'duplicate plug-in id {entry.spec!r}'
                    else:
                        seen_ids.add(entry.plugin.id)
            entries.append(entry)
        registry = cls(entries, errors, clock)
        for entry in entries:
            registry._refresh_health(entry, force=True)
        return registry

    @staticmethod
    def _parse_entry(item: Any, index: int, errors: List[str]) -> Optional[_Entry]:
        if not isinstance(item, dict) or not isinstance(item.get('id'), str) or not item['id'].strip():
            errors.append(f'QS_PLUGINS[{index}] must be an object with a string "id"')
            return None
        enabled = item.get('enabled', True)
        settings = item.get('settings', {})
        if not isinstance(enabled, bool) or not isinstance(settings, dict):
            errors.append(f'{item["id"]!r}: "enabled" must be a boolean and "settings" an object')
            return None
        return _Entry(spec=item['id'].strip(), enabled=enabled, settings=settings)

    @classmethod
    def _load(cls, entry: _Entry) -> None:
        try:
            plugin_class = cls._resolve_class(entry.spec)
            plugin = plugin_class(entry.settings)
            cls._validate(plugin)
        except Exception as exc:  # noqa: BLE001 - any failure here must only disable this plug-in
            entry.load_error = _describe(exc)
            logger.warning('plug-in %s could not be loaded: %s', entry.spec, entry.load_error)
            return
        entry.plugin = plugin

    @staticmethod
    def _resolve_class(spec: str) -> type:
        if spec.startswith('module:'):
            parts = spec.split(':')
            if len(parts) != 3 or not _MODULE_PATH_RE.match(parts[1]) or not _CLASS_NAME_RE.match(parts[2]):
                raise ValueError('expected module:<package.module>:<ClassName>')
            module = importlib.import_module(parts[1])
            return getattr(module, parts[2])
        if spec not in BUILTIN_IDS or not _BUILTIN_ID_RE.match(spec):
            raise ValueError(f'unknown built-in plug-in; available: {", ".join(BUILTIN_IDS)}')
        module = importlib.import_module(f'{__package__}.builtin.{spec}')
        return module.PLUGIN

    @staticmethod
    def _validate(plugin: Any) -> None:
        for attribute in ('id', 'version', 'kind'):
            if not isinstance(getattr(plugin, attribute, None), str) or not getattr(plugin, attribute):
                raise TypeError(f'plug-in must declare a non-empty string "{attribute}"')
        if plugin.kind not in KINDS:
            raise ValueError(f'kind must be one of {", ".join(KINDS)}')
        if not isinstance(getattr(plugin, 'required_iam', None), list):
            raise TypeError('plug-in must declare required_iam as a list of IAM statements')
        for method in ('healthcheck',) + _REQUIRED_METHODS[plugin.kind]:
            if not callable(getattr(plugin, method, None)):
                raise TypeError(f'a {plugin.kind} plug-in must implement {method}()')

    def usage_providers(self) -> List[_GuardedUsageProvider]:
        return [_GuardedUsageProvider(e) for e in self._active(KIND_USAGE_PROVIDER)]

    def notifiers(self) -> List[_GuardedNotifier]:
        return [_GuardedNotifier(e) for e in self._active(KIND_NOTIFIER)]

    def tool_functions(self) -> List[Callable]:
        functions: List[Callable] = []
        for entry in self._active(KIND_TOOL):
            try:
                tools = list(entry.plugin.tools())
                if not all(callable(t) for t in tools):
                    raise TypeError('tools() must return callables')
            except Exception as exc:  # noqa: BLE001
                entry.runtime_error = _describe(exc)
                logger.warning('plug-in %s failed in tools: %s', entry.plugin_id, entry.runtime_error)
                continue
            entry.runtime_error = ''
            functions.extend(tools)
        return functions

    def required_iam(self) -> List[dict]:
        """IAM statements of every active plug-in, for the deployment to turn into policy."""
        return [statement for e in self._entries if e.active for statement in e.plugin.required_iam]

    def status(self) -> List[dict]:
        rows = [{'id': 'QS_PLUGINS', 'version': '', 'kind': '', 'enabled': True, 'healthy': False,
                 'error': message} for message in self._config_errors]
        for entry in self._entries:
            rows.append(self._status_row(entry))
        return rows

    def _status_row(self, entry: _Entry) -> dict:
        if not entry.enabled:
            return {'id': entry.spec, 'version': '', 'kind': '', 'enabled': False, 'healthy': None,
                    'error': ''}
        if entry.plugin is None:
            return {'id': entry.spec, 'version': '', 'kind': '', 'enabled': True, 'healthy': False,
                    'error': entry.load_error}
        self._refresh_health(entry)
        error = entry.health_error or entry.runtime_error
        return {'id': entry.plugin.id, 'version': entry.plugin.version, 'kind': entry.plugin.kind,
                'enabled': True, 'healthy': not error, 'error': error}

    def _active(self, kind: str) -> List[_Entry]:
        return [e for e in self._entries if e.active and e.plugin.kind == kind]

    def _refresh_health(self, entry: _Entry, force: bool = False) -> None:
        if not entry.active:
            return
        now = self._clock()
        if (not force and entry.health_checked_at is not None
                and now - entry.health_checked_at < HEALTH_TTL_SECONDS):
            return
        try:
            entry.plugin.healthcheck()
            entry.health_error = ''
        except Exception as exc:  # noqa: BLE001
            entry.health_error = _describe(exc)
            logger.warning('plug-in %s healthcheck failed: %s', entry.plugin_id, entry.health_error)
        entry.health_checked_at = now
