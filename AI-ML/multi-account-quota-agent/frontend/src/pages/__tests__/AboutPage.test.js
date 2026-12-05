// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

import { act } from 'react';
import { createRoot } from 'react-dom/client';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import AboutPage, { KNOWN_LIMITATION } from '../AboutPage';
import * as endpoints from '../../lib/endpoints';
import { normalizeModel } from '../../lib/model';

jest.mock('../../lib/endpoints');

globalThis.IS_REACT_ACT_ENVIRONMENT = true;

let container;
let root;

async function render() {
  container = document.createElement('div');
  document.body.appendChild(container);
  root = createRoot(container);
  await act(async () => {
    root.render(<AboutPage />);
  });
  return createWrapper(container);
}

const Q1 = 'Where does Multi-Account Quota Agent fit in an enterprise with many accounts and organizations?';
const Q2 = 'What does it cost to host in my account?';
const Q3 = 'How is every action tracked, and where is the data stored?';

const MODEL = normalizeModel({
  chat: {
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
    price: { input_usd_per_million: 3, output_usd_per_million: 15 },
    price_status: 'set',
  },
  scan: { status: 'ok', model_id: 'global.anthropic.claude-sonnet-4-6', kind: 'profile', routing: 'global', family: 'claude', prompt_caching: true, degraded: [], price: { input_usd_per_million: 3, output_usd_per_million: 15 }, price_status: 'set', same_as_chat: true },
});

const headerText = (wrapper) => wrapper.findHeader().getElement().textContent;
const find = (wrapper, question) => wrapper.findAllContainers().find((candidate) => candidate.findHeader() && headerText(candidate) === question);
const textOf = (wrapper) => wrapper.getElement().textContent;

beforeEach(() => {
  jest.resetAllMocks();
  endpoints.fetchPlugins.mockResolvedValue([]);
  endpoints.fetchModel.mockResolvedValue(MODEL);
});

afterEach(async () => {
  await act(async () => root.unmount());
  container.remove();
});

describe('AboutPage customer questions', () => {
  test('opens with the three questions, each in its own container, before the rest of the page', async () => {
    const wrapper = await render();
    const headers = wrapper.findAllContainers().map((candidate) => (candidate.findHeader() ? headerText(candidate) : ''));

    expect(headers.slice(0, 3)).toEqual([Q1, Q2, Q3]);
    expect(headers).toContain('What it does');
    expect(headers).not.toContain('How it compares');
    expect(textOf(wrapper)).not.toContain('Automatic Management');
    expect(textOf(wrapper)).not.toContain('Quota Monitor');
  });

  test('multi-account: hub, spoke role, ExternalId, Cognito groups, CloudTrail and the document', async () => {
    const text = textOf(find(await render(), Q1));

    expect(text).toContain('One hub per environment');
    expect(text).toContain('One read-only spoke role per account');
    expect(text).toContain('CloudFormation, a StackSet or the console');
    expect(text).toContain('One ExternalId per account');
    expect(text).toContain('Per-user access by Cognito group');
    expect(text).toContain('Cognito sub');
    expect(text).toContain('CloudTrail');
    expect(text).toContain('docs/MULTI_ACCOUNT.md');
  });

  test('multi-account: an account, an organization or a delegated administrator, and one external id per account or per organization', async () => {
    const text = textOf(find(await render(), Q1));

    expect(text).toContain('Account, organization or delegated administrator');
    expect(text).toContain(
      'register one account id, an organization id (o-...), or use a delegated administrator account that already has delegated permissions. The hub imports the member accounts. Each member still needs the read-only role, which a StackSet can roll out.'
    );
    expect(text).toContain('One ExternalId per account, or one per organization');
    expect(text).toContain('the external id is not a secret; the role trusts only the hub roles by ARN and account.');
  });

  test('multi-account: the old statement that organizations are not a feature of the product is gone', async () => {
    const text = textOf(await render());

    expect(text).not.toContain('Works across organizations');
    expect(text).not.toContain('not an AWS Organizations feature');
    expect(text).not.toContain('in any AWS Organization');
    expect(text).not.toContain('One ExternalId per account:');
  });

  test('cost: two parts, the estimate formula, per-user caps, the document, and no number at all', async () => {
    const text = textOf(find(await render(), Q2));

    expect(text).toContain('a fixed monthly infrastructure cost');
    expect(text).toContain('a model cost for each answer');
    expect(text).toContain('input tokens x input price + output tokens x output price + cache read tokens x cache read price + cache write tokens x cache write price');
    expect(text).toContain('daily request cap and a daily token cap');
    expect(text).toContain('when the model has a price');
    expect(text).toContain('Chat says that the price is not set');
    expect(text).toContain('docs/COST_ESTIMATE.md');
    // The figures are kept in docs/COST_ESTIMATE.md; none is printed here.
    expect(text).not.toMatch(/\d/);
    expect(text).not.toMatch(/\$|USD|dollar|cent\b|cents\b|percent|%/i);
  });

  test('audit: who, what, when and where from, append-only, where it is stored, hashes, and how to see it', async () => {
    const text = textOf(find(await render(), Q3));

    expect(text).toContain('Who, what, when and from where');
    for (const field of ['Cognito sub', 'email', 'groups', 'correlation ID', 'source IP address', 'request ID']) {
      expect(text).toContain(field);
    }
    expect(text).toContain('explicit IAM deny');
    expect(text).toContain('DynamoDB audit table');
    expect(text).toContain('point-in-time recovery');
    expect(text).toContain('S3 bucket with Object Lock');
    expect(text).toContain('Retention is a deployment parameter');
    expect(text).toContain('hash and a length');
    expect(text).toContain('View audit trail');
    expect(text).toContain('docs/AUDIT.md');
  });

  test('the documents are named as text: the three containers hold no link', async () => {
    const wrapper = await render();
    for (const question of [Q1, Q2, Q3]) {
      const card = find(wrapper, question);
      expect(card.getElement().querySelectorAll('a')).toHaveLength(0);
      expect(card.getElement().querySelectorAll('code')).toHaveLength(1);
    }
  });

  test('the three documents the answers rely on are named: MULTI_ACCOUNT, COST and AUDIT', async () => {
    const text = textOf(await render());

    for (const document of ['docs/MULTI_ACCOUNT.md', 'docs/COST_ESTIMATE.md', 'docs/AUDIT.md']) expect(text).toContain(document);
  });

  test('the known limitation is stated with its exact sentence and the document that holds the commands', async () => {
    const text = textOf(await render());

    expect(text).toContain('Services without quota data');
    expect(text).toContain('A quota with neither a metric nor a plug-in is listed with its value but shows no utilization.');
    expect(text).toContain(KNOWN_LIMITATION);
    expect(KNOWN_LIMITATION).toBe(
      'Multi-Account Quota Agent shows a utilization percentage only for quotas that have a usage metric or that a usage-provider plug-in covers (the built-in plug-in covers the Amazon Bedrock rate quotas). A service that lists no quotas needs a separate solution. A quota with neither a metric nor a plug-in is listed with its value but shows no utilization. Most of the AWS Elemental Media Services are in one of these two groups. Check a service with the commands in docs/SERVICES.md before you rely on Multi-Account Quota Agent for it.'
    );
  });

  test('what it does lists Workloads and Model with their documented sentences, and the scan covers the workloads that are switched on', async () => {
    const wrapper = await render();
    const text = textOf(wrapper.findAllContainers().find((candidate) => candidate.findHeader() && headerText(candidate) === 'What it does'));

    expect(text).toContain('Workloads: a saved scope of services, accounts and Regions with its own dashboard, fed by the scheduled scan, so a dashboard survives a reload.');
    expect(text).toContain('Model: you choose the model with the ModelId parameter; the cost estimate is shown only for models with a known price.');
    expect(text).toContain('of the workloads that are switched on');
    expect(text).toContain('account, organization and workload change');
    expect(text).toContain('Many accounts: the hub assumes a read-only role in each account you register and in each member account of a registered organization.');
  });

  test('cause lookup says that it is off in the member accounts of the organization onboarding stack unless diagnostic reads are switched on', async () => {
    const wrapper = await render();
    const text = textOf(wrapper.findAllContainers().find((candidate) => candidate.findHeader() && headerText(candidate) === 'What it does'));

    expect(text).toContain('Cause lookup: lists the principals behind recent CloudTrail API calls for the quotas closest to their limits.');
    expect(text).toContain('In member accounts that the organization onboarding stack rolls out, it is off unless that stack was deployed with EnableDiagnosticReads set to true.');
  });

  test('the AI model panel follows what it does', async () => {
    const wrapper = await render();
    const headers = wrapper.findAllContainers().map((candidate) => (candidate.findHeader() ? headerText(candidate) : ''));

    // The header text of this container carries its description too.
    const model = headers.findIndex((header) => header.startsWith('AI model'));
    expect(model).toBe(headers.indexOf('What it does') + 1);
    expect(endpoints.fetchModel).toHaveBeenCalledTimes(1);
    expect(textOf(wrapper)).toContain('global.anthropic.claude-sonnet-4-6');
    expect(textOf(wrapper)).toContain('Data location: a global inference profile may process requests in any supported commercial Region; see docs/MODELS.md.');
  });

  test('the page uses plain hyphens and no emoji', async () => {
    const text = textOf(await render());

    expect(text).not.toMatch(/[\u2013\u2014]/);
    expect(text).not.toMatch(/\p{Extended_Pictographic}/u);
  });

  test('the statements the code contradicted are gone: the quota list is cached, run steps expire, the server keeps the conversation', async () => {
    const text = textOf(await render());

    expect(text).not.toContain('It does not read a cache.');
    expect(text).toContain('cache that the scheduled fleet scan keeps warm');
    expect(text).not.toContain('Pipeline runs are kept in the audit log for your sign-in.');
    expect(text).toContain('the step data behind a run for 30 days');
    expect(text).not.toContain('Chat history is kept in this browser tab only.');
    expect(text).toContain('kept on the server for 24 hours by default');
    expect(text).not.toContain('alarms and a budget keep spend bounded');
  });
});
