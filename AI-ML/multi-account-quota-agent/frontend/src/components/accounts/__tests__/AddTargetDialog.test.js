// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

import { act } from 'react';
import { createRoot } from 'react-dom/client';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import AddTargetDialog from '../AddTargetDialog';

globalThis.IS_REACT_ACT_ENVIRONMENT = true;

let container;
let root;
const onContinue = jest.fn();
const onDismiss = jest.fn();

async function mount(props = {}) {
  container = document.createElement('div');
  document.body.appendChild(container);
  root = createRoot(container);
  await act(async () => root.render(<AddTargetDialog visible onDismiss={onDismiss} onContinue={onContinue} organizationsEnabled {...props} />));
  return createWrapper(document.body).findAllModals().find((modal) => modal.isVisible());
}

const enter = async (modal, text) => {
  await act(async () => modal.findContent().findInput().setInputValue(text));
  await act(async () => modal.findFooter().findAll('button').find((button) => button.getElement().textContent === 'Continue').click());
};

beforeEach(() => jest.resetAllMocks());
afterEach(async () => {
  await act(async () => root.unmount());
  container.remove();
});

describe('AddTargetDialog', () => {
  test('has one field, Account ID or organization ID', async () => {
    const modal = await mount();
    expect(modal.findHeader().getElement().textContent).toBe('Add account or organization');
    expect(modal.findContent().findAllInputs()).toHaveLength(1);
    expect(modal.findContent().getElement().textContent).toContain('Account ID or organization ID');
  });

  test('12 digits go to the account wizard', async () => {
    const modal = await mount();
    await enter(modal, ' 333333333333 ');
    expect(onContinue).toHaveBeenCalledWith({ kind: 'account', id: '333333333333' });
  });

  test('an id that starts with o- goes to the organization wizard', async () => {
    const modal = await mount();
    await enter(modal, 'o-abcde12345');
    expect(onContinue).toHaveBeenCalledWith({ kind: 'organization', id: 'o-abcde12345' });
  });

  test.each(['', 'abc', '12345', 'ou-ab12-11111111', 'r-ab12', 'O-ABCDE12345'])('refuses %p with the explanation', async (text) => {
    const modal = await mount();
    await enter(modal, text);
    expect(onContinue).not.toHaveBeenCalled();
    expect(modal.findContent().getElement().textContent).toContain('Enter a 12-digit account ID or an organization ID that starts with o-.');
  });

  test('when organization onboarding is off, an organization id shows how to turn it on and an account id still works', async () => {
    const modal = await mount({ organizationsEnabled: false });
    await enter(modal, 'o-abcde12345');
    expect(onContinue).not.toHaveBeenCalled();
    expect(modal.findContent().getElement().textContent).toContain(
      'Organization onboarding is off. Set the stack parameter AllowedOrganizationIds to o-abcde12345 and update the stack (docs/IMPLEMENTATION_GUIDE.md, section 4).'
    );
    await enter(modal, '333333333333');
    expect(onContinue).toHaveBeenCalledWith({ kind: 'account', id: '333333333333' });
  });

  test('Cancel dismisses the dialog', async () => {
    const modal = await mount();
    await act(async () => modal.findFooter().findAll('button').find((button) => button.getElement().textContent === 'Cancel').click());
    expect(onDismiss).toHaveBeenCalled();
  });
});
