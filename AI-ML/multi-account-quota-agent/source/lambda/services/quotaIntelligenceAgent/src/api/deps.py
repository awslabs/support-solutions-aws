# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Lazily constructed, process-wide collaborators of the handler.

Each accessor builds its object on first use and caches it for the life of the
container. Construction is lazy so that a missing optional table or package
surfaces on the route that needs it, and so tests can replace an accessor.
"""

import functools
import importlib
import os
from typing import Dict, Tuple

from agent.core import QuotaIntelligenceAgent
from agent.model_config import chat_model_id_from_env, scan_model_id_from_env
from data.models import AgentConfig
from dedupe import ProactiveDeduper
from errors import ErrorHandler
from limits import UsageLimiter
from session.store import SessionStore

_agents: Dict[Tuple[str, bool], QuotaIntelligenceAgent] = {}


@functools.lru_cache(maxsize=None)
def audit_writer():
    from audit import AuditWriter
    return AuditWriter()


@functools.lru_cache(maxsize=None)
def audit_reader():
    from audit import AuditReader
    return AuditReader()


@functools.lru_cache(maxsize=None)
def account_registry():
    from accounts.factory import get_account_registry
    # The registry the client factory reads, so a register or remove is seen by the next tool call at once.
    return get_account_registry()


@functools.lru_cache(maxsize=None)
def plugin_registry():
    from plugins.registry import PluginRegistry
    return PluginRegistry.shared()


@functools.lru_cache(maxsize=None)
def session_store() -> SessionStore:
    return SessionStore()


@functools.lru_cache(maxsize=None)
def limiter() -> UsageLimiter:
    return UsageLimiter()


@functools.lru_cache(maxsize=None)
def deduper() -> ProactiveDeduper:
    return ProactiveDeduper()


@functools.lru_cache(maxsize=None)
def error_handler() -> ErrorHandler:
    return ErrorHandler()


def workload_store():
    """The process-wide WorkloadStore. It lives in the workloads package (one instance whichever module asks)."""
    import workloads
    return workloads.workload_store()


def snapshot_store():
    """The process-wide SnapshotStore. It lives in the workloads package (one instance whichever module asks)."""
    import workloads
    return workloads.snapshot_store()


def chat_model_id() -> str:
    """The chat model id as configured (MODEL_ID). Raises ModelConfigError when it is unset or malformed; nothing is
    substituted, and an exception is never cached."""
    return chat_model_id_from_env()


def proactive_model_id() -> str:
    """Model for event-driven analyses: PROACTIVE_MODEL_ID when set, otherwise the chat model, as configured."""
    return scan_model_id_from_env()


def agent(model_id: str, with_sessions: bool = True) -> QuotaIntelligenceAgent:
    """One agent per (model, persistence) pair; chat persists history, proactive runs do not."""
    key = (model_id, with_sessions)
    if key not in _agents:
        config = AgentConfig(
            hub_account_id=os.environ.get('HUB_ACCOUNT_ID', ''),
            aws_region=os.environ.get('AWS_REGION', 'us-east-1'),
            model_id=model_id,
            warn_threshold_pct=float(os.environ.get('WARN_THRESHOLD', '80.0')),
            critical_threshold_pct=float(os.environ.get('CRITICAL_THRESHOLD', '90.0')),
        )
        _agents[key] = QuotaIntelligenceAgent(config, session_store=session_store() if with_sessions else None)
    return _agents[key]


def clear_caches() -> None:
    """Drop every cached collaborator. Used by tests."""
    _agents.clear()
    for accessor in (audit_writer, audit_reader, account_registry, plugin_registry, session_store, limiter,
                     deduper, error_handler):
        accessor.cache_clear()
    for package in ('accounts', 'workloads'):      # the packages own their caches, the workload and snapshot stores among them
        clear = getattr(importlib.import_module(package), 'clear_caches', None)
        if callable(clear):
            clear()
