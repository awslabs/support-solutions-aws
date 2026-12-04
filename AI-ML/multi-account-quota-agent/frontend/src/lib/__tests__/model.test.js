// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

// lib/model.js: the normalizer of GET /model and the three label helpers.
import { PRICE_NOT_SET, cachingLabel, normalizeModel, priceLabel, pricePair, routingLabel } from '../model';

const CHAT = {
  status: 'ok',
  model_id: 'global.anthropic.claude-sonnet-4-6',
  kind: 'profile',
  routing: 'global',
  family: 'claude',
  region: 'eu-west-1',
  prompt_caching: true,
  temperature: true,
  thinking_by_default: false,
  max_output_tokens: 1536,
  degraded: [],
  price: { input_usd_per_million: 3.0, output_usd_per_million: 15.0 },
  price_status: 'set',
};

describe('normalizeModel', () => {
  test('keeps both roles with the capabilities, the price and the scan marker of the wire answer', () => {
    const model = normalizeModel({ chat: CHAT, scan: { ...CHAT, same_as_chat: true } });

    expect(model.chat).toMatchObject({
      status: 'ok',
      modelId: 'global.anthropic.claude-sonnet-4-6',
      kind: 'profile',
      routing: 'global',
      family: 'claude',
      region: 'eu-west-1',
      promptCaching: true,
      temperature: true,
      thinkingByDefault: false,
      maxOutputTokens: 1536,
      degraded: [],
      price: { inputUsdPerMillion: 3, outputUsdPerMillion: 15 },
      priceStatus: 'set',
      sameAsChat: false,
    });
    expect(model.scan.sameAsChat).toBe(true);
  });

  test('an invalid configuration keeps the reason and the message of both roles and says nothing else', () => {
    const invalid = { status: 'invalid', reason: 'invalid_model_id', message: 'The configured model id is not valid.' };
    const model = normalizeModel({ chat: invalid, scan: { ...invalid, same_as_chat: true } });

    expect(model.chat).toMatchObject({ status: 'invalid', reason: 'invalid_model_id', message: 'The configured model id is not valid.', modelId: '', price: null, degraded: [] });
    expect(model.scan).toMatchObject({ status: 'invalid', sameAsChat: true });
  });

  test('missing or malformed data reads as an invalid configuration, never as a thrown error', () => {
    for (const raw of [undefined, null, 'x', 7, [], {}, { chat: 'x', scan: null }]) {
      const model = normalizeModel(raw);
      expect(model.chat.status).toBe('invalid');
      expect(model.scan.status).toBe('invalid');
      expect(model.chat.degraded).toEqual([]);
    }
  });

  test('a status other than ok is invalid', () => {
    expect(normalizeModel({ chat: { ...CHAT, status: 'degraded' }, scan: CHAT }).chat.status).toBe('invalid');
  });

  test('price not set: a null price, a zero part, a missing part or the explicit status all give price null', () => {
    const cases = [
      { price: null, price_status: 'not_set' },
      { price: { input_usd_per_million: 0, output_usd_per_million: 15 }, price_status: 'set' },
      { price: { input_usd_per_million: 3, output_usd_per_million: 0 }, price_status: 'set' },
      { price: { input_usd_per_million: 3 }, price_status: 'set' },
      { price: undefined, price_status: undefined },
      { price: { input_usd_per_million: 3, output_usd_per_million: 15 }, price_status: 'not_set' },
      { price: { input_usd_per_million: -1, output_usd_per_million: 15 }, price_status: 'set' },
      { price: { input_usd_per_million: '3', output_usd_per_million: '15' }, price_status: 'set' },
    ];
    for (const override of cases) {
      const role = normalizeModel({ chat: { ...CHAT, ...override }, scan: CHAT }).chat;
      expect(role.price).toBeNull();
      expect(role.priceStatus).toBe('not_set');
    }
  });

  test('degraded keeps only the feature names', () => {
    const role = normalizeModel({ chat: { ...CHAT, degraded: ['cache', 7, '', 'temperature', null] }, scan: CHAT }).chat;
    expect(role.degraded).toEqual(['cache', 'temperature']);
    expect(normalizeModel({ chat: { ...CHAT, degraded: 'cache' }, scan: CHAT }).chat.degraded).toEqual([]);
  });

  test('a capability that is not exactly true reads as off, and a token limit that is not a number as unknown', () => {
    const role = normalizeModel({ chat: { ...CHAT, prompt_caching: 'yes', temperature: 1, max_output_tokens: '1536' }, scan: CHAT }).chat;
    expect(role.promptCaching).toBe(false);
    expect(role.temperature).toBe(false);
    expect(role.maxOutputTokens).toBeNull();
  });
});

describe('priceLabel', () => {
  test('prints both prices with two decimals', () => {
    expect(priceLabel({ input_usd_per_million: 3, output_usd_per_million: 15 })).toBe('$3.00 in / $15.00 out per million tokens');
    expect(priceLabel({ inputUsdPerMillion: 3.3, outputUsdPerMillion: 16.5 })).toBe('$3.30 in / $16.50 out per million tokens');
  });

  test('a price that needs more decimals keeps them', () => {
    expect(priceLabel({ inputUsdPerMillion: 0.075, outputUsdPerMillion: 0.3 })).toBe('$0.075 in / $0.30 out per million tokens');
  });

  test('null, undefined, a zero part and a missing part read "Price not set"', () => {
    expect(PRICE_NOT_SET).toBe('Price not set');
    for (const price of [null, undefined, {}, 'x', { inputUsdPerMillion: 0, outputUsdPerMillion: 15 }, { inputUsdPerMillion: 3, outputUsdPerMillion: 0 }, { inputUsdPerMillion: 3 }]) {
      expect(priceLabel(price)).toBe('Price not set');
    }
  });

  test('pricePair gives the normalized pair or null', () => {
    expect(pricePair({ input_usd_per_million: 1, output_usd_per_million: 5 })).toEqual({ inputUsdPerMillion: 1, outputUsdPerMillion: 5 });
    expect(pricePair({ input_usd_per_million: 0, output_usd_per_million: 5 })).toBeNull();
  });
});

describe('routingLabel', () => {
  test('names the three routings', () => {
    expect(routingLabel('global')).toBe('Global inference profile');
    expect(routingLabel('geographic')).toBe('Geographic inference profile');
    expect(routingLabel('single_region')).toBe('Model id without an inference profile');
  });

  test('anything else is not determined', () => {
    expect(routingLabel('')).toBe('Not determined');
    expect(routingLabel('unknown')).toBe('Not determined');
    expect(routingLabel(undefined)).toBe('Not determined');
  });
});

describe('cachingLabel', () => {
  const role = (patch) => normalizeModel({ chat: { ...CHAT, ...patch }, scan: CHAT }).chat;

  test('On, Off for a family without caching, and Off when the model rejected it', () => {
    expect(cachingLabel(role({}))).toBe('On');
    expect(cachingLabel(role({ prompt_caching: false }))).toBe('Off (not used for this model family)');
    expect(cachingLabel(role({ degraded: ['cache'] }))).toBe('Off (the model rejected it)');
  });

  test('a rejected temperature does not change the caching cell', () => {
    expect(cachingLabel(role({ degraded: ['temperature'] }))).toBe('On');
  });

  test('an invalid role shows a dash', () => {
    expect(cachingLabel(normalizeModel(null).chat)).toBe('-');
    expect(cachingLabel(undefined)).toBe('-');
  });
});
