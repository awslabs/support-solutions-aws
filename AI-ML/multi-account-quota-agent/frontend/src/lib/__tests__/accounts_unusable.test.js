// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

import {
  ORGANIZATION_WAITING_REASON,
  isSelectionRefusal,
  isSelectionRefusalError,
  normalizeAccountSummary,
  organizationUsable,
  selectionRefusedMessage,
  splitSelectors,
} from '../accounts';
import { ApiError } from '../api';

const ORG_A = 'o-abcde12345';
const ORG_B = 'o-waiting1234';
const OU = 'ou-ab12-11111111';
const summary = normalizeAccountSummary({
  total: 8,
  standalone: 1,
  organizations: [
    { org_id: ORG_A, alias: 'Acme', accounts: 4, by_status: { active: 0, pending_role: 3, disabled: 0, error: 1 }, ous: [] },
    { org_id: ORG_B, alias: 'Newco', accounts: 3, by_status: { active: 0, pending_role: 2, disabled: 1, error: 0 }, ous: [] },
  ],
});

describe('which organizations a selector can still match', () => {
  test('an organization is usable with an active account or one with an access error, not with pending or disabled ones only', () => {
    expect(organizationUsable(summary.organizations[0])).toBe(true);
    expect(organizationUsable(summary.organizations[1])).toBe(false);
    expect(organizationUsable(undefined)).toBe(false);
    expect(ORGANIZATION_WAITING_REASON).toMatch(/waiting for the Multi-Account Quota Agent role/);
  });

  test('splitSelectors drops organizations and units that cannot match and keeps everything else', () => {
    const selectors = ['*', 'self', '222222222222', ORG_A, `${ORG_A}/${OU}`, ORG_B, `${ORG_B}/${OU}`, 'o-unknown1234', 'o-unknown1234/ou-ab12-22222222'];
    expect(splitSelectors(selectors, summary)).toEqual({
      kept: ['*', 'self', '222222222222', ORG_A, `${ORG_A}/${OU}`],
      removed: [ORG_B, `${ORG_B}/${OU}`, 'o-unknown1234', 'o-unknown1234/ou-ab12-22222222'],
    });
  });

  test('splitSelectors tolerates an empty summary and bad input', () => {
    expect(splitSelectors([ORG_A], { organizations: [] })).toEqual({ kept: [], removed: [ORG_A] });
    expect(splitSelectors(undefined, undefined)).toEqual({ kept: [], removed: [] });
  });
});

describe('the refusal of an unusable selection', () => {
  test('is a 404 whose code is account_not_found', () => {
    expect(isSelectionRefusal(404, { error: 'account_not_found' })).toBe(true);
    expect(isSelectionRefusal(404, { error: 'workload_not_found' })).toBe(false);
    expect(isSelectionRefusal(400, { error: 'account_not_found' })).toBe(false);
    expect(isSelectionRefusal(404, null)).toBe(false);
    expect(isSelectionRefusalError(new ApiError('x', 404, 'c', 'account_not_found'))).toBe(true);
    expect(isSelectionRefusalError(new ApiError('x', 500, 'c', 'account_not_found'))).toBe(false);
    expect(isSelectionRefusalError(null)).toBe(false);
  });

  test('is explained in the console words, with the reference', () => {
    const text = selectionRefusedMessage('srv-12345678');
    expect(text).toContain('Part of your account selection cannot be used right now');
    expect(text.endsWith('Reference: srv-12345678.')).toBe(true);
    expect(selectionRefusedMessage()).not.toContain('Reference');
  });
});
