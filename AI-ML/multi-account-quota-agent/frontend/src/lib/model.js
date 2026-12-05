// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

// Pure helpers for the model settings (GET /model). Nothing here touches React.
//
// normalizeModel is the contract of fetchModel in lib/endpoints.js: every fetcher resolves already-normalized data.
// The wire answer is { chat, scan }; each role is { status: 'ok', model_id, kind, routing, family, ... } or, for an invalid
// configuration, { status: 'invalid', reason, message }. Both roles are present in both cases.
import { asText, isNumber } from './format';

export const PRICE_NOT_SET = 'Price not set';

const ROUTING_LABELS = {
  global: 'Global inference profile',
  geographic: 'Geographic inference profile',
  single_region: 'Model id without an inference profile',
};

// "Global inference profile", "Geographic inference profile", "Model id without an inference profile".
export const routingLabel = (routing) => ROUTING_LABELS[routing] || 'Not determined';

// A price in dollars: two decimals, three or four when the price needs them (0.075 is not "$0.08").
function dollars(value) {
  const fixed = value.toFixed(2);
  if (Number(fixed) === value) return `$${fixed}`;
  return `$${String(Number(value.toFixed(4)))}`;
}

// The two list prices of a model, from the normalized shape or the wire shape; null unless both are above zero.
export function pricePair(price) {
  if (!price || typeof price !== 'object') return null;
  const input = isNumber(price.inputUsdPerMillion) ? price.inputUsdPerMillion : price.input_usd_per_million;
  const output = isNumber(price.outputUsdPerMillion) ? price.outputUsdPerMillion : price.output_usd_per_million;
  if (!isNumber(input) || !isNumber(output) || input <= 0 || output <= 0) return null;
  return { inputUsdPerMillion: input, outputUsdPerMillion: output };
}

// "$3.00 in / $15.00 out per million tokens", or "Price not set" when the price is missing or either part is 0.
export function priceLabel(price) {
  const pair = pricePair(price);
  if (!pair) return PRICE_NOT_SET;
  return `${dollars(pair.inputUsdPerMillion)} in / ${dollars(pair.outputUsdPerMillion)} out per million tokens`;
}

// The Prompt caching cell: "On", "Off (not used for this model family)", or "Off (the model rejected it)" after the model
// refused a cache point (the feature list `degraded` then contains "cache").
export function cachingLabel(role) {
  if (!role || role.status !== 'ok') return '-';
  if (role.degraded.includes('cache')) return 'Off (the model rejected it)';
  return role.promptCaching ? 'On' : 'Off (not used for this model family)';
}

const textList = (value) => (Array.isArray(value) ? value.filter((item) => typeof item === 'string' && item) : []);

// One role of the answer. A role that is not an object reads as invalid, so the console never shows a half-built row.
function normalizeRole(raw) {
  if (!raw || typeof raw !== 'object') {
    return { status: 'invalid', reason: 'unavailable', message: '', modelId: '', routing: '', sameAsChat: false, degraded: [], price: null, priceStatus: 'not_set', raw };
  }
  const status = raw.status === 'ok' ? 'ok' : 'invalid';
  const price = status === 'ok' && raw.price_status !== 'not_set' ? pricePair(raw.price) : null;
  return {
    status,
    modelId: asText(raw.model_id),
    kind: asText(raw.kind),
    routing: asText(raw.routing),
    family: asText(raw.family),
    region: asText(raw.region),
    promptCaching: raw.prompt_caching === true,
    temperature: raw.temperature === true,
    thinkingByDefault: raw.thinking_by_default === true,
    maxOutputTokens: isNumber(raw.max_output_tokens) ? raw.max_output_tokens : null,
    degraded: textList(raw.degraded),
    price,
    priceStatus: price ? 'set' : 'not_set',
    reason: asText(raw.reason),
    message: asText(raw.message),
    sameAsChat: raw.same_as_chat === true,
    raw,
  };
}

// GET /model answers { chat, scan }; both are present, also for an invalid configuration.
export function normalizeModel(raw) {
  const data = raw && typeof raw === 'object' ? raw : {};
  return { chat: normalizeRole(data.chat), scan: normalizeRole(data.scan) };
}
