# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Core agent: one Strands Agent per request on top of a shared model and tool set.

Conversation state lives in the session store, keyed by the signed-in user, never in
this object. The model client and the tool list are stateless and are built once
per container; the Strands Agent (which owns the message history) is created for
each turn from the stored history. That is what keeps two users from ever sharing a
conversation, however warm the container is.
"""

import copy
import dataclasses
import logging
import os
import time
from typing import Any, Callable, List, Optional, Sequence

from strands import Agent, ModelRetryStrategy
from strands.hooks import BeforeModelCallEvent, HookProvider
from strands.models import BedrockModel

from agent.model_capabilities import (DEGRADED, cache_in_use, degradable_feature, degrade_note, model_kwargs,
                                      profile_for)
from agent.model_config import guardrail_settings
from agent.prompts import AccountLabel, build_deployment_notes, build_system_prompt
from agent.response_text import visible_text
from agent.usage import extract_tool_calls, extract_usage, partial_usage
from context import RequestContext, get_current_context, reset_current_context, set_current_context
from data.models import AgentConfig, AgentResponse
from errors.bedrock import ModelTooSlow, find_cause
from observability import emit_metric
from plugins.registry import PluginRegistry
from session.store import SessionStore
from settings import env_int
from tools import core_tools

logger = logging.getLogger(__name__)

MAX_OUTPUT_TOKENS = int(os.environ.get('MAX_OUTPUT_TOKENS', '1536') or 1536)  # a chat turn must fit the 29 s gateway window
# API Gateway cuts a request off at 29 s, so model throttling must surface quickly as a
# retryable error instead of Strands' default backoff of up to several minutes.
_MODEL_RETRY = {'max_attempts': 3, 'initial_delay': 2, 'max_delay': 4}
# API Gateway answers 504 at 29 s while the Lambda would go on calling the model and bill the tokens. A turn that is past
# this many seconds does not start a further model call (the tool loop makes several per turn).
MODEL_TURN_BUDGET_SECONDS = 22
# Account labels listed by name in the system prompt; a larger fleet is summarised.
PROMPT_ACCOUNT_LIST_MAX = env_int('PROMPT_ACCOUNT_LIST_MAX', 20)
# One retry per feature (the registry refuses a feature that is already off) and at most this many per turn.
MAX_DEGRADE_RETRIES_PER_TURN = 2


def _now() -> float:
    return time.monotonic()


class _TurnBudgetHook(HookProvider):
    """Stops a turn before a further model call once MODEL_TURN_BUDGET_SECONDS have passed since it began."""

    def __init__(self, model_id: str, started: float, clock: Callable[[], float]):
        self._model_id = model_id
        self._started = started
        self._clock = clock
        self.model_calls = 0

    def register_hooks(self, registry: Any, **kwargs: Any) -> None:
        registry.add_callback(BeforeModelCallEvent, self._before_model_call)

    def _before_model_call(self, event: Any) -> None:
        self.model_calls += 1
        if self.model_calls > 1 and self._clock() - self._started > MODEL_TURN_BUDGET_SECONDS:
            raise ModelTooSlow(self._model_id)


def load_tools() -> List[Callable]:
    """Core tools plus the tools of every healthy plug-in."""
    tools = list(core_tools())
    try:
        tools.extend(PluginRegistry.shared().tool_functions())
    except Exception:  # noqa: BLE001 - a broken plug-in must never take chat down
        logger.exception('Could not load plug-in tools; continuing with core tools')
    return tools


def _accessible_accounts(ctx: RequestContext) -> List[Any]:
    from accounts.factory import get_client_factory

    return list(get_client_factory().accounts_for_ctx(ctx))


class QuotaIntelligenceAgent:
    def __init__(self, config: AgentConfig, session_store: Optional[SessionStore] = None,
                 tools: Optional[Sequence[Callable]] = None,
                 accounts_provider: Callable[[RequestContext], Sequence[Any]] = _accessible_accounts):
        self.config = config
        self._sessions = session_store
        self._accounts_provider = accounts_provider
        self._cache = os.environ.get('ENABLE_PROMPT_CACHE', 'true').lower() == 'true'
        self._increases_enabled = os.environ.get('ALLOW_QUOTA_INCREASE', 'false').lower() == 'true'
        self._tools = list(tools) if tools is not None else load_tools()
        self._profile = profile_for(config.model_id)
        self.model = self._build_model()
        logger.info('Initialized QuotaIntelligenceAgent with model %s and %d tools', config.model_id, len(self._tools))

    def invoke(self, message: str, session_id: str, accounts: Sequence[str] = (), regions: Sequence[str] = (),
               workload_scope: Optional[Any] = None, selection_note: str = '') -> AgentResponse:
        """Run one turn for the caller in the current request context.

        Raises on model or tool-loop failure; nothing is saved in that case, so the
        caller can retry the same turn against the unchanged stored history. The raised
        exception carries `partial_usage` (token summary or None) for the calls already made.

        When Amazon Bedrock rejects the temperature or a cache point for this model, the feature is switched off for the
        model and the turn is built again from the unchanged history (once per feature, at most twice per turn, and only
        while no tool has run, so no tool call is ever replayed). `workload_scope` and `selection_note` are the per-caller
        lines of the deployment notes: the workload the user works on, and the note that the selection
        matched more accounts than the analysis uses.
        """
        ctx = get_current_context() or RequestContext.system()
        # The tools see the accounts the user selected through the context, so that a tool which fans out over accounts and is
        # called without a list stays inside the selection the prompt told the model to keep to.
        token = set_current_context(dataclasses.replace(ctx, selected_accounts=tuple(accounts))) if accounts else None
        try:
            return self._run_turn(ctx, message, session_id, accounts, regions, workload_scope, selection_note)
        finally:
            if token is not None:
                reset_current_context(token)

    def _run_turn(self, ctx: RequestContext, message: str, session_id: str, accounts: Sequence[str],
                  regions: Sequence[str], workload_scope: Optional[Any], selection_note: str) -> AgentResponse:
        history = self._sessions.load(ctx.actor.sub, session_id) if self._sessions else []
        model_id = self.config.model_id
        started = _now()
        degrade_retries = 0
        while True:
            budget = _TurnBudgetHook(model_id, started, _now)
            agent = Agent(
                model=self.model,
                tools=self._tools,
                system_prompt=self._system_prompt(ctx, accounts, regions, selection_note, workload_scope),
                messages=copy.deepcopy(history),  # Strands appends to the list it is given
                callback_handler=None,
                retry_strategy=ModelRetryStrategy(**_MODEL_RETRY),
                hooks=[budget],
            )
            try:
                result = agent(message)
                break
            except Exception as exc:
                feature = degradable_feature(exc)
                if (feature is not None and degrade_retries < MAX_DEGRADE_RETRIES_PER_TURN
                        and not agent.event_loop_metrics.tool_metrics and DEGRADED.add(model_id, feature)):
                    degrade_retries += 1
                    logger.warning(degrade_note(feature, model_id, exc))
                    emit_metric('ModelFeatureDegraded', 1, 'Count')
                    self.model = self._build_model()
                    continue
                # Model calls that completed before the failure were billed; hand their tokens to the caller.
                usage = partial_usage(agent, model_id)
                slow = find_cause(exc, ModelTooSlow)   # Strands wraps what a hook raises in an EventLoopException
                if slow is not None:
                    slow.partial_usage = usage
                    raise slow from exc
                exc.partial_usage = usage
                raise
        if self._sessions:
            self._sessions.save(ctx.actor.sub, session_id, agent.messages)
        return AgentResponse(
            message=visible_text(str(result)),
            session_id=session_id,
            usage=extract_usage(result, model_id, degraded=sorted(DEGRADED.disabled(model_id))),
            tool_calls=extract_tool_calls(agent.messages, history, result),
        )

    def _system_prompt(self, ctx: RequestContext, accounts: Sequence[str], regions: Sequence[str],
                       selection_note: str = '', workload_scope: Optional[Any] = None):
        directory, labels = None, []
        try:
            if self._accounts_provider is _accessible_accounts:
                # The bounded description of the fleet from the cached listing (no per-turn Query, at most
                # PROMPT_ACCOUNT_LIST_MAX labels, never the name of an imported account).
                from accounts.factory import get_account_registry

                directory = get_account_registry().directory_summary(ctx, label_limit=PROMPT_ACCOUNT_LIST_MAX)
            else:   # a provider injected by a caller or a test keeps handing over the labels
                labels = [AccountLabel(a.alias, a.account_id) for a in self._accounts_provider(ctx)]
        except Exception:  # noqa: BLE001 - the chat still works against the hub account
            logger.exception('Could not list accessible accounts for the system prompt')
        notes = build_deployment_notes(self.config.aws_region, labels, self._increases_enabled, accounts, regions,
                                       directory=directory, selection_note=selection_note, workload_scope=workload_scope)
        # The system prompt's cache point follows the same decision as the tool cache point of the model.
        cache = cache_in_use(self._profile, cache_enabled=self._cache, disabled=DEGRADED.disabled(self.config.model_id))
        return build_system_prompt(notes, cache=cache)

    def _build_model(self) -> BedrockModel:
        kwargs = model_kwargs(self._profile, purpose='chat', base_max_tokens=MAX_OUTPUT_TOKENS,
                              cache_enabled=self._cache, disabled=DEGRADED.disabled(self.config.model_id))
        kwargs['region_name'] = self.config.aws_region
        kwargs.update(guardrail_settings())
        return BedrockModel(**kwargs)
