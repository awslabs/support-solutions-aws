# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""What Multi-Account Quota Agent may ask of a model, derived from its id alone.

Pure: no boto3 and no Strands import. The rules are keyed on the provider and the model family, never on a hand-kept
list of ids or Regions, and they are conservative for an id they do not know: no prompt caching, a temperature, and a
larger output budget in case the model reasons before it answers. The rest is learned at run time: when Amazon Bedrock
rejects the temperature or a cache point for a model, the feature is switched off for that model once (one retry per
feature, at most two per turn) and the container remembers it.
"""

import re
import threading
from dataclasses import dataclass
from typing import Any, Dict, FrozenSet, Iterator, Optional, Set

# A geography or global prefix of an inference profile id: "global.", "us.", "eu.", "apac.", "us-gov.", "jp.", "in." ...
# The lookahead demands a further "provider." segment, and the prefix is matched only at the start, so ids such as
# "deepseek.v3.2" or "qwen.qwen3-235b-a22b-2507-v1:0" are never read as a profile and dots are never counted.
GEO_RE = re.compile(r'^(global|apac|[a-z]{2}(?:-[a-z]+)?)\.(?=[a-z0-9-]+\.)')
_CLAUDE_RE = re.compile(
    r'anthropic\.claude-(?P<tier>[a-z]+)-(?P<major>\d+)(?:-(?P<minor>\d{1,2}))?(?=-|:|$)')

TEMPERATURE = 0.1
OUTPUT_TOKEN_FLOOR = {'chat': 4096, 'scan': 2048}
SCAN_MAX_OUTPUT_TOKENS = 600     # the base output budget of the fleet scan summary
_MAX_CAUSE_DEPTH = 5


@dataclass(frozen=True)
class ModelProfile:
    model_id: str
    kind: str                  # 'model' | 'profile'
    routing: str               # 'single_region' | 'geographic' | 'global'
    provider: str              # the segment before the first dot of the id without its profile prefix
    family: str                # 'claude' | 'nova' | 'other'
    thinking_by_default: bool  # generation 5 Claude: adaptive thinking on, tokens counted inside max_tokens
    prompt_cache: bool
    temperature: bool
    plain: bool                # a model known not to reason by default: keeps the base output budget


def routing_of(model_id: str) -> str:
    value = (model_id or '').strip()
    match = GEO_RE.match(value)
    if not match:
        return 'single_region'
    return 'global' if match.group(1) == 'global' else 'geographic'


def profile_for(model_id: str) -> ModelProfile:
    value = (model_id or '').strip()
    kind = 'profile' if GEO_RE.match(value) else 'model'
    rest = GEO_RE.sub('', value, count=1)
    provider = rest.split('.', 1)[0]
    if rest.startswith('anthropic.claude'):
        family = 'claude'
    elif rest.startswith('amazon.nova'):
        family = 'nova'
    else:
        family = 'other'

    thinking = False
    if family == 'claude':
        found = _CLAUDE_RE.search(rest)
        thinking = bool(found) and int(found.group('major')) >= 5
        # Claude lists system, messages and tools in its prompt-cache tables. A generation 5 model thinks by default and
        # thinking cannot be combined with a temperature.
        return ModelProfile(model_id=value, kind=kind, routing=routing_of(value), provider=provider, family=family,
                            thinking_by_default=thinking, prompt_cache=True, temperature=not thinking, plain=not thinking)
    return ModelProfile(model_id=value, kind=kind, routing=routing_of(value), provider=provider, family=family,
                        thinking_by_default=False, prompt_cache=False, temperature=True, plain=False)


def model_kwargs(profile: ModelProfile, *, purpose: str, base_max_tokens: int, cache_enabled: bool,
                 disabled: FrozenSet[str]) -> Dict[str, Any]:
    """BedrockModel arguments for the profile; the caller adds the Region and the guardrail.

    No additionalModelRequestFields is ever sent. `disabled` holds the features that Bedrock rejected for this model."""
    kwargs: Dict[str, Any] = {'model_id': profile.model_id}
    if profile.temperature and 'temperature' not in disabled:
        kwargs['temperature'] = TEMPERATURE
    kwargs['max_tokens'] = base_max_tokens if profile.plain else max(base_max_tokens, OUTPUT_TOKEN_FLOOR[purpose])
    if cache_enabled and profile.prompt_cache and 'cache' not in disabled:
        kwargs['cache_tools'] = 'default'
    return kwargs


def cache_in_use(profile: ModelProfile, *, cache_enabled: bool, disabled: FrozenSet[str]) -> bool:
    """Whether prompt caching is on for this model: the system prompt's cache point follows the same decision."""
    return bool(cache_enabled and profile.prompt_cache and 'cache' not in disabled)


def _chain(exc: Optional[BaseException]) -> Iterator[BaseException]:
    seen: Set[int] = set()
    pending = [(exc, 0)]
    while pending:
        current, depth = pending.pop(0)
        if current is None or id(current) in seen or depth > _MAX_CAUSE_DEPTH:
            continue
        seen.add(id(current))
        yield current
        for nxt in (getattr(current, 'original_exception', None), current.__cause__, current.__context__):
            pending.append((nxt, depth + 1))


def client_error_code(exc: BaseException) -> str:
    """Error.Code of the first Bedrock-style error inside exc, or ''."""
    for current in _chain(exc):
        response = getattr(current, 'response', None)
        error = response.get('Error') if isinstance(response, dict) else None
        if isinstance(error, dict):
            return str(error.get('Code', '') or '')
    return ''


def degrade_note(feature: str, model_id: str, exc: BaseException) -> str:
    """The text of the WARNING log line for a switched-off feature: the feature, the model id and the error code only."""
    return f'model feature degraded: feature={feature} model_id={model_id} error_code={client_error_code(exc)}'


def degradable_feature(exc: BaseException) -> Optional[str]:
    """'cache' or 'temperature' when exc is a Bedrock ValidationException that names that feature, else None.

    The error code gates; the message only picks the feature (its wording is not a documented contract)."""
    for current in _chain(exc):
        response = getattr(current, 'response', None)
        error = response.get('Error') if isinstance(response, dict) else None
        if not isinstance(error, dict):
            continue
        if str(error.get('Code', '')).lower() != 'validationexception':
            return None
        message = str(error.get('Message') or current).lower()
        if 'temperature' in message:
            return 'temperature'
        if 'cachepoint' in message or 'cache point' in message or 'caching' in message:
            return 'cache'
        return None
    return None


class DegradeRegistry:
    """Features switched off per configured model id, remembered for the life of the container."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._features: Dict[str, Set[str]] = {}

    def add(self, model_id: str, feature: str) -> bool:
        """Switch `feature` off for the model; True only the first time (so a feature is retried once)."""
        with self._lock:
            current = self._features.setdefault(model_id, set())
            if feature in current:
                return False
            current.add(feature)
            return True

    def disabled(self, model_id: str) -> FrozenSet[str]:
        with self._lock:
            return frozenset(self._features.get(model_id, ()))

    def clear(self) -> None:
        with self._lock:
            self._features.clear()


DEGRADED = DegradeRegistry()
