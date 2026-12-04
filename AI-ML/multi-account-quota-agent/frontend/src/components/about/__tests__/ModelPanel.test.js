// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

import { act } from 'react';
import { createRoot } from 'react-dom/client';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import ModelPanel from '../ModelPanel';
import { ApiError } from '../../../lib/api';
import * as endpoints from '../../../lib/endpoints';
import { normalizeModel } from '../../../lib/model';

jest.mock('../../../lib/endpoints');

globalThis.IS_REACT_ACT_ENVIRONMENT = true;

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
const DEFAULT_MODEL = normalizeModel({ chat: CHAT, scan: { ...CHAT, same_as_chat: true } });
const UNPRICED = { price: null, price_status: 'not_set' };

let container;
let root;

async function render() {
  container = document.createElement('div');
  document.body.appendChild(container);
  root = createRoot(container);
  await act(async () => {
    root.render(<ModelPanel />);
  });
  return createWrapper(container);
}

const rowsOf = (wrapper) => wrapper.findTable().findRows().map((row) => row.getElement().textContent);
// Row and column positions of the Cloudscape test utils start at 1.
const cellsOf = (wrapper, index) => [1, 2, 3, 4, 5].map((column) => wrapper.findTable().findBodyCell(index + 1, column).getElement().textContent);
const alerts = (wrapper) => wrapper.findAllAlerts();
// The status icon names the type of an alert to a screen reader: "Error" or "Information".
const typeOf = (alert) => alert.find('[role="img"]').getElement().getAttribute('aria-label');

beforeEach(() => {
  jest.resetAllMocks();
});

afterEach(async () => {
  await act(async () => root.unmount());
  container.remove();
});

describe('ModelPanel', () => {
  test('the container is titled AI model, says who changes the models, and the table has its label', async () => {
    endpoints.fetchModel.mockResolvedValue(DEFAULT_MODEL);
    const wrapper = await render();

    expect(wrapper.findHeader().getElement().textContent).toContain('AI model');
    expect(container.textContent).toContain(
      'The models this deployment calls on Amazon Bedrock. An administrator changes them with the ModelId and ProactiveModelId stack parameters.'
    );
    expect(wrapper.findTable().find('table').getElement().getAttribute('aria-label')).toBe('Models used by this deployment');
    expect(wrapper.findTable().findColumnHeaders().map((header) => header.getElement().textContent)).toEqual([
      'Role',
      'Model id',
      'Routing',
      'Prompt caching',
      'Price',
    ]);
  });

  test('the default model: both rows, the scan row says "Same as chat", routing, caching and the price', async () => {
    endpoints.fetchModel.mockResolvedValue(DEFAULT_MODEL);
    const wrapper = await render();

    expect(rowsOf(wrapper)).toHaveLength(2);
    expect(cellsOf(wrapper, 0)).toEqual([
      'Chat and analysis',
      'global.anthropic.claude-sonnet-4-6',
      'Global inference profile',
      'On',
      '$3.00 in / $15.00 out per million tokens',
    ]);
    expect(cellsOf(wrapper, 1)).toEqual(['Fleet scan summary', 'Same as chat', 'Global inference profile', 'On', '$3.00 in / $15.00 out per million tokens']);
    expect(alerts(wrapper)).toHaveLength(0);
  });

  test('a distinct scan model shows its own id, routing and caching', async () => {
    endpoints.fetchModel.mockResolvedValue(
      normalizeModel({
        chat: { ...CHAT, model_id: 'eu.anthropic.claude-sonnet-4-6', routing: 'geographic' },
        scan: { ...CHAT, model_id: 'amazon.nova-lite-v1:0', kind: 'model', routing: 'single_region', family: 'nova', prompt_caching: false, ...UNPRICED, same_as_chat: false },
      })
    );
    const wrapper = await render();

    expect(cellsOf(wrapper, 0).slice(1, 3)).toEqual(['eu.anthropic.claude-sonnet-4-6', 'Geographic inference profile']);
    expect(cellsOf(wrapper, 1)).toEqual(['Fleet scan summary', 'amazon.nova-lite-v1:0', 'Model id without an inference profile', 'Off (not used for this model family)', 'Price not set']);
  });

  test('data location: the sentence is shown for a global profile and only then', async () => {
    endpoints.fetchModel.mockResolvedValue(DEFAULT_MODEL);
    await render();
    expect(container.textContent).toContain(
      'Data location: a global inference profile may process requests in any supported commercial Region; see docs/MODELS.md.'
    );
    expect(container.textContent).toContain('geography prefix such as us., eu., au. or jp.');
    await act(async () => root.unmount());
    container.remove();

    endpoints.fetchModel.mockResolvedValue(normalizeModel({ chat: { ...CHAT, routing: 'geographic' }, scan: { ...CHAT, routing: 'geographic', same_as_chat: true } }));
    await render();
    expect(container.textContent).not.toContain('Data location');
    await act(async () => root.unmount());
    container.remove();

    endpoints.fetchModel.mockResolvedValue(normalizeModel({ chat: { ...CHAT, routing: 'single_region' }, scan: { ...CHAT, routing: 'single_region', same_as_chat: true } }));
    await render();
    expect(container.textContent).not.toContain('Data location');
  });

  test('the sentence is shown when only the scan model is global', async () => {
    endpoints.fetchModel.mockResolvedValue(normalizeModel({ chat: { ...CHAT, routing: 'geographic' }, scan: { ...CHAT, routing: 'global', model_id: 'global.anthropic.claude-haiku-4-5' } }));
    await render();
    expect(container.textContent).toContain('Data location');
  });

  test('prompt caching: Off when the model rejected a cache point, whatever the family capability', async () => {
    endpoints.fetchModel.mockResolvedValue(normalizeModel({ chat: { ...CHAT, degraded: ['cache'] }, scan: { ...CHAT, degraded: ['cache'], same_as_chat: true } }));
    const wrapper = await render();

    expect(cellsOf(wrapper, 0)[3]).toBe('Off (the model rejected it)');
    expect(cellsOf(wrapper, 1)[3]).toBe('Off (the model rejected it)');
  });

  test('a rejected temperature setting is explained and leaves the caching cell alone', async () => {
    endpoints.fetchModel.mockResolvedValue(normalizeModel({ chat: { ...CHAT, degraded: ['temperature'] }, scan: { ...CHAT, same_as_chat: true } }));
    const wrapper = await render();

    expect(container.textContent).toContain('rejected the temperature setting');
    expect(cellsOf(wrapper, 0)[3]).toBe('On');
  });

  test('price not set: the row says so and an information alert explains the missing cost estimate', async () => {
    endpoints.fetchModel.mockResolvedValue(
      normalizeModel({ chat: { ...CHAT, model_id: 'eu.amazon.nova-pro-v1:0', ...UNPRICED }, scan: { ...CHAT, model_id: 'eu.amazon.nova-pro-v1:0', ...UNPRICED, same_as_chat: true } })
    );
    const wrapper = await render();

    expect(cellsOf(wrapper, 0)[4]).toBe('Price not set');
    expect(cellsOf(wrapper, 1)[4]).toBe('Price not set');
    const [info] = alerts(wrapper);
    expect(alerts(wrapper)).toHaveLength(1);
    expect(typeOf(info)).toBe('Information');
    expect(info.getElement().textContent).toContain('Answers show no cost estimate for a model without a price. Set InputUsdPerMillion and OutputUsdPerMillion to see one.');
  });

  test('a priced chat model with an unpriced scan model shows no alert: the alert is about answers', async () => {
    endpoints.fetchModel.mockResolvedValue(
      normalizeModel({ chat: CHAT, scan: { ...CHAT, model_id: 'amazon.nova-lite-v1:0', ...UNPRICED, same_as_chat: false } })
    );
    const wrapper = await render();

    expect(cellsOf(wrapper, 1)[4]).toBe('Price not set');
    expect(alerts(wrapper)).toHaveLength(0);
  });

  test('an invalid configuration: an error alert with the returned message, no table and no price alert', async () => {
    const message = 'No model is configured. Set the ModelId stack parameter.';
    endpoints.fetchModel.mockResolvedValue(
      normalizeModel({ chat: { status: 'invalid', reason: 'not_configured', message }, scan: { status: 'invalid', reason: 'not_configured', message, same_as_chat: true } })
    );
    const wrapper = await render();

    const found = alerts(wrapper);
    expect(found).toHaveLength(1);
    expect(typeOf(found[0])).toBe('Error');
    expect(found[0].findHeader().getElement().textContent).toBe('The model is not configured correctly');
    expect(found[0].getElement().textContent).toContain(message);
    expect(found[0].getElement().textContent.match(/No model is configured/g)).toHaveLength(1);
    expect(wrapper.findTable()).toBeNull();
    expect(container.textContent).not.toContain('Data location');
  });

  test('an invalid configuration without a message still says what is wrong', async () => {
    endpoints.fetchModel.mockResolvedValue(normalizeModel({ chat: { status: 'invalid' }, scan: { status: 'invalid', same_as_chat: true } }));
    const wrapper = await render();

    expect(alerts(wrapper)[0].getElement().textContent).toContain('not valid');
  });

  test('loading shows a spinner with the text "Loading model settings"', async () => {
    let finish;
    endpoints.fetchModel.mockReturnValue(new Promise((resolve) => (finish = resolve)));
    const wrapper = await render();

    expect(container.textContent).toContain('Loading model settings');
    expect(wrapper.findSpinner()).not.toBeNull();
    expect(wrapper.findTable()).toBeNull();

    await act(async () => finish(DEFAULT_MODEL));
    expect(container.textContent).not.toContain('Loading model settings');
    expect(rowsOf(wrapper)).toHaveLength(2);
  });

  test('a failed load shows the error with its reference and loads again on Try again', async () => {
    endpoints.fetchModel.mockRejectedValueOnce(new ApiError('The request failed with HTTP 500. Reference: model-12345678.', 500, 'model-12345678'));
    endpoints.fetchModel.mockResolvedValueOnce(DEFAULT_MODEL);
    const wrapper = await render();

    const [error] = alerts(wrapper);
    expect(typeOf(error)).toBe('Error');
    expect(error.findHeader().getElement().textContent).toBe('Could not load the model settings.');
    expect(error.getElement().textContent).toContain('Reference: model-12345678');
    expect(wrapper.findTable()).toBeNull();

    const retry = wrapper.findAllButtons().find((button) => button.getElement().textContent.trim() === 'Try again');
    await act(async () => retry.click());

    expect(endpoints.fetchModel).toHaveBeenCalledTimes(2);
    expect(alerts(wrapper)).toHaveLength(0);
    expect(rowsOf(wrapper)).toHaveLength(2);
  });

  test('an empty answer is a load failure, not a blank panel', async () => {
    endpoints.fetchModel.mockResolvedValue(undefined);
    const wrapper = await render();

    expect(alerts(wrapper)[0].findHeader().getElement().textContent).toBe('Could not load the model settings.');
  });

  test('the panel reads /model once and never asks for a Bedrock call', async () => {
    endpoints.fetchModel.mockResolvedValue(DEFAULT_MODEL);
    await render();

    expect(endpoints.fetchModel).toHaveBeenCalledTimes(1);
  });

  test('plain text only: no em dash, no en dash, no emoji', async () => {
    endpoints.fetchModel.mockResolvedValue(DEFAULT_MODEL);
    await render();

    expect(container.textContent).not.toMatch(/[\u2013\u2014]/);
    expect(container.textContent).not.toMatch(/\p{Extended_Pictographic}/u);
  });
});
