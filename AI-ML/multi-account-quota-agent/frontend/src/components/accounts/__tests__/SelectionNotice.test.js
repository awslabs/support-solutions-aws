// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

import { act } from 'react';
import { createRoot } from 'react-dom/client';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import { AccountDirectoryProvider, useAccountDirectory } from '../AccountDirectory';
import SelectionNotice from '../SelectionNotice';
import { normalizeAccounts } from '../../../lib/accounts';
import * as endpoints from '../../../lib/endpoints';

jest.mock('../../../lib/endpoints');

globalThis.IS_REACT_ACT_ENVIRONMENT = true;

let container;
let root;
let directory;
function Probe() {
  directory = useAccountDirectory();
  return null;
}

async function mount(children) {
  container = document.createElement('div');
  document.body.appendChild(container);
  root = createRoot(container);
  await act(async () => root.render(children));
  return createWrapper(container);
}

beforeEach(() => {
  jest.resetAllMocks();
  localStorage.clear();
  endpoints.fetchAccounts.mockResolvedValue(normalizeAccounts({ accounts: [{ account_id: 'self', is_hub: true }] }));
});
afterEach(async () => {
  await act(async () => root.unmount());
  container.remove();
});

const NOTE = { matched: 40, used: 25, truncated: true };
const TEXT = 'Your selection matches 40 accounts. Interactive questions and runs use the first 25. Choose an organizational unit, or create a workload for scheduled coverage.';

describe('SelectionNotice', () => {
  test('shows nothing until an answer reports a truncated selection', async () => {
    await mount(
      <AccountDirectoryProvider user={{ sub: 'u-1', groups: [] }}>
        <SelectionNotice />
        <Probe />
      </AccountDirectoryProvider>
    );
    expect(container.textContent).toBe('');
    await act(async () => directory.reportSelection({ matched: 4, used: 4, truncated: false }));
    expect(container.textContent).toBe('');
  });

  test('says how many accounts matched and how many were used, and can be dismissed', async () => {
    const wrapper = await mount(
      <AccountDirectoryProvider user={{ sub: 'u-1', groups: [] }}>
        <SelectionNotice />
        <Probe />
      </AccountDirectoryProvider>
    );
    await act(async () => directory.reportSelection(NOTE));
    expect(container.textContent).toContain(TEXT);
    expect(wrapper.findAlert().getElement().textContent).toContain(TEXT);
    await act(async () => wrapper.findAlert().findDismissButton().click());
    expect(container.textContent).toBe('');
  });

  test('a newer report shows again after a dismissal', async () => {
    const wrapper = await mount(
      <AccountDirectoryProvider user={{ sub: 'u-1', groups: [] }}>
        <SelectionNotice />
        <Probe />
      </AccountDirectoryProvider>
    );
    await act(async () => directory.reportSelection(NOTE));
    await act(async () => wrapper.findAlert().findDismissButton().click());
    await act(async () => directory.reportSelection({ matched: 90, used: 25, truncated: true }));
    expect(container.textContent).toContain('Your selection matches 90 accounts.');
  });

  test('takes the note as a prop when a page has its own', async () => {
    await mount(<SelectionNotice selection={NOTE} />);
    expect(container.textContent).toContain(TEXT);
    await act(async () => root.render(<SelectionNotice selection={null} />));
    expect(container.textContent).toBe('');
  });
});

describe('RemovedSelectionNotice', () => {
  test('names what was taken out of the selection and can be dismissed', async () => {
    const dismiss = jest.fn();
    jest.spyOn(require('../AccountDirectory'), 'useAccountDirectory').mockReturnValue({ removedSelectors: ['Newco', 'Acme / Production'], dismissRemovedSelectors: dismiss });
    const { RemovedSelectionNotice, removedSelectorsText } = require('../SelectionNotice');
    const host = document.createElement('div');
    document.body.appendChild(host);
    const hostRoot = createRoot(host);
    await act(async () => hostRoot.render(<RemovedSelectionNotice />));
    expect(host.textContent).toContain(removedSelectorsText(['Newco', 'Acme / Production']));
    expect(host.textContent).toContain('Newco, Acme / Production');
    await act(async () => host.querySelector('button[aria-label="Dismiss"]').click());
    expect(dismiss).toHaveBeenCalledTimes(1);

    jest.spyOn(require('../AccountDirectory'), 'useAccountDirectory').mockReturnValue({ removedSelectors: [], dismissRemovedSelectors: dismiss });
    await act(async () => hostRoot.render(<RemovedSelectionNotice />));
    expect(host.textContent).toBe('');
    await act(async () => hostRoot.unmount());
    host.remove();
    jest.restoreAllMocks();
  });
});
