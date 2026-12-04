// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

import { act } from 'react';
import { createRoot } from 'react-dom/client';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import DetectedQuotas from '../DetectedQuotas';
import { accountIndex, normalizeAccounts } from '../../../lib/accounts';
import { accountId, rawAccounts } from '../../../testing/accountFixtures';

jest.mock('../../shared/QuotaUtilizationChart', () => ({
  __esModule: true,
  default: () => null,
  plottedQuotas: () => [],
}));
jest.mock('../../shared/useStatusColors', () => ({
  __esModule: true,
  default: () => ({ colors: {}, probe: null }),
}));

globalThis.IS_REACT_ACT_ENVIRONMENT = true;

let container;
let root;

async function mount(props) {
  container = document.createElement('div');
  document.body.appendChild(container);
  root = createRoot(container);
  await act(async () => root.render(<DetectedQuotas {...props} />));
  return createWrapper(container);
}

afterEach(async () => {
  await act(async () => root.unmount());
  container.remove();
});

const quota = (n, extra = {}) => ({ service: 'ec2', quota_code: `L-${n}`, quota_name: `Quota ${n}`, current_usage: 8, limit: 10, utilization_pct: 80, status: 'WARN', adjustable: true, ...extra });

describe('DetectedQuotas over accounts', () => {
  test('shows an Account column when the quotas come from several accounts, named from the registry or the run', async () => {
    const detect = {
      quotas: [quota(1, { account_id: accountId(1) }), quota(2, { account_id: accountId(2) }), quota(3, { account_id: accountId(700), account_alias: 'Far away' })],
    };
    const wrapper = await mount({ detect, accounts: normalizeAccounts({ accounts: rawAccounts(2) }) });
    const text = wrapper.findTable().getElement().textContent;
    expect(text).toContain('Account');
    expect(text).toContain('Account 0001 (…0001)');
    expect(text).toContain(`Far away (…${accountId(700).slice(-4)})`);
  });

  test('takes the registry as a Map as well, and hides the column for a single account', async () => {
    const registry = accountIndex(normalizeAccounts({ accounts: rawAccounts(2) }));
    const single = await mount({ detect: { quotas: [quota(1, { account_id: accountId(1) }), quota(2, { account_id: accountId(1) })] }, accounts: registry });
    expect(single.findTable().getElement().textContent).not.toContain('Account 0001');
  });

  test('1,000 quotas of 1,000 accounts render one page of ten rows', async () => {
    const quotas = Array.from({ length: 1000 }, (_, i) => quota(i, { account_id: accountId(i + 1) }));
    const wrapper = await mount({ detect: { quotas }, accounts: accountIndex(normalizeAccounts({ accounts: rawAccounts(100) })) });
    expect(wrapper.findTable().findRows()).toHaveLength(10);
  });
});
