// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

// A save error is announced to screen readers as well as shown: the Cloudscape Alert is not a live region.
import { act } from 'react';
import { createRoot } from 'react-dom/client';
import AnnouncedAlert from '../AnnouncedAlert';

global.IS_REACT_ACT_ENVIRONMENT = true;

let container;
let root;

beforeEach(() => {
  jest.useFakeTimers();
  container = document.createElement('div');
  document.body.appendChild(container);
  root = createRoot(container);
});
afterEach(async () => {
  await act(async () => root.unmount());
  container.remove();
  jest.useRealTimers();
});

const assertive = () =>
  Array.from(document.querySelectorAll('[aria-live="assertive"]'))
    .map((node) => node.textContent)
    .join(' ');

describe('AnnouncedAlert', () => {
  test('shows the message and announces header and text assertively', async () => {
    await act(async () => root.render(<AnnouncedAlert type="error" header="The account could not be registered">Quota exceeded. Reference: abc-12345678.</AnnouncedAlert>));
    expect(container.textContent).toContain('The account could not be registered');
    expect(container.textContent).toContain('Quota exceeded. Reference: abc-12345678.');
    await act(async () => jest.advanceTimersByTime(5000));
    expect(assertive()).toContain('The account could not be registered. Quota exceeded. Reference: abc-12345678.');
  });

  test('announces the text alone when there is no header', async () => {
    await act(async () => root.render(<AnnouncedAlert type="error">Too many workloads.</AnnouncedAlert>));
    await act(async () => jest.advanceTimersByTime(5000));
    expect(assertive()).toContain('Too many workloads.');
  });
});
