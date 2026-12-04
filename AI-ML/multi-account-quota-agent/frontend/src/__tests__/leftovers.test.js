// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

// Code that no page used was removed; these checks keep it from coming back by accident.
import * as accounts from '../lib/accounts';
import * as chatPage from '../pages/ChatPage';
import { useAccountDirectory } from '../components/accounts/AccountDirectory';

// react-markdown is an ES module that this jest setup does not transform; the chat page is only imported here.
jest.mock('../components/chat/MarkdownContent', () => ({ __esModule: true, default: () => null }));
jest.mock('../components/chat/CodeBlock', () => ({ __esModule: true, default: () => null }));

describe('removed leftovers', () => {
  test('the account directory offers one way to choose accounts: setSelection with selectors', () => {
    // Without a provider the hook returns the default value, which lists every member of the context.
    const members = Object.keys(useAccountDirectoryDefault());
    expect(members).toContain('setSelection');
    expect(members).not.toContain('setSelectedIds');
    expect(accounts.selectionFromIds).toBeUndefined();
    expect(accounts.selectionFromSelectors).toBeInstanceOf(Function);
  });

  test('the chat page does not translate selector events: the workload directory validates the id it is given', () => {
    expect(chatPage.chosenWorkloadId).toBeUndefined();
  });
});

function useAccountDirectoryDefault() {
  const React = require('react');
  const { renderToStaticMarkup } = require('react-dom/server');
  let value;
  function Probe() {
    value = useAccountDirectory();
    return null;
  }
  renderToStaticMarkup(React.createElement(Probe));
  return value;
}
