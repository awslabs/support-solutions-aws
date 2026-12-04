// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

// The suites that mount the whole console need more than Jest's 5 second default on a busy machine (see setupTests.js).
// The limit is read from the runner's global, where jest.setTimeout stores it.
describe('the test runner limit', () => {
  test('allows 30 seconds per test, so a loaded machine does not turn slow tests into failures', () => {
    expect(global[Symbol.for('TEST_TIMEOUT_SYMBOL')]).toBe(30000);
  });
});
