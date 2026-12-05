// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

import { MAX_REGION_LENGTH, isRegionName } from '../accounts';

// The old check was a regular expression with a repeated group and no length limit. It is kept here only as a reference oracle for
// short inputs. It is joined at run time from its parts because the production code no longer contains it.
const OLD_PARTS = ['^[a-z]{2}', '(', '-[a-z]+', ')+', '-\\d$'];
const OLD = new RegExp(OLD_PARTS.join(''));

const VALID = [
  'us-east-1', 'us-east-2', 'us-west-1', 'us-west-2', 'eu-west-1', 'eu-central-1', 'eu-north-1', 'eu-south-2',
  'ap-southeast-4', 'ap-southeast-5', 'ap-northeast-3', 'ap-south-2', 'sa-east-1', 'af-south-1', 'me-central-1',
  'il-central-1', 'mx-central-1', 'ca-west-1', 'us-gov-west-1', 'us-gov-east-1', 'cn-north-1', 'cn-northwest-1',
  'us-iso-east-1', 'us-iso-west-1', 'us-isob-east-1', 'eu-isoe-west-1', 'eu-isof-south-1',
];
const INVALID = [
  '', ' ', 'us-east-', 'us-east', 'us-east-1\n', ' us-east-1', 'us-east-1 ', 'US-east-1', 'us-East-1', 'us--east-1',
  '-us-east-1', 'u-east-1', 'usa-east-1', 'us-east-12', 'us-east-x', 'us-1', 'us-1-1', 'mars-1', 'us east',
  'us-east-1-', 'us-eást-1', 'us-east-٣', 'us_east_1', 'us-east-1;ls', null, undefined, 12, ['us-east-1'], {},
];

describe('isRegionName', () => {
  test.each(VALID)('accepts %s', (name) => {
    expect(isRegionName(name)).toBe(true);
    expect(OLD.test(name)).toBe(true);
  });

  test.each(INVALID.map((value) => [String(JSON.stringify(value)), value]))('refuses %s', (_label, value) => {
    expect(isRegionName(value)).toBe(false);
  });

  test('the longest Region name is well inside the cap', () => {
    expect(Math.max(...VALID.map((name) => name.length))).toBeLessThanOrEqual(15);
    expect(MAX_REGION_LENGTH).toBeGreaterThan(15);
  });

  test('text over the cap is refused even when the shape fits', () => {
    const name = `ab${'-a'.repeat(20)}-1`;
    expect(name.length).toBeGreaterThan(MAX_REGION_LENGTH);
    expect(OLD.test(name)).toBe(true); // the one intended difference from the old expression
    expect(isRegionName(name)).toBe(false);
    const padded = `us-${'a'.repeat(MAX_REGION_LENGTH - 5)}-1`;
    expect(padded).toHaveLength(MAX_REGION_LENGTH);
    expect(isRegionName(padded)).toBe(true);
    expect(isRegionName(`${padded}a`)).toBe(false);
  });

  test('the cap is exactly 32 characters: a name of valid shape is accepted at 32 and refused at 33', () => {
    const atCap = `us-${'a'.repeat(27)}-1`;
    const overCap = `us-${'a'.repeat(28)}-1`;
    expect(MAX_REGION_LENGTH).toBe(32);
    expect([atCap.length, overCap.length]).toEqual([32, 33]);
    expect(OLD.test(atCap)).toBe(true);
    expect(OLD.test(overCap)).toBe(true); // same shape: only the length differs
    expect(isRegionName(atCap)).toBe(true);
    expect(isRegionName(overCap)).toBe(false);
  });

  test('the cap is exactly 32 characters with several parts', () => {
    const atCap = `ab-${'cdefg-'.repeat(4)}hij-1`;
    const overCap = `ab-${'cdefg-'.repeat(4)}hijk-1`;
    expect([atCap.length, overCap.length]).toEqual([32, 33]);
    expect(OLD.test(atCap)).toBe(true);
    expect(OLD.test(overCap)).toBe(true);
    expect(isRegionName(atCap)).toBe(true);
    expect(isRegionName(overCap)).toBe(false);
  });

  test('gives the same answer as the old expression on every short string', () => {
    const alphabet = ['a', 'b', '-', '1', 'A', '\n', '٣'];
    const differences = [];
    let checked = 0;
    let level = [''];
    for (let length = 0; length <= 7; length += 1) {
      for (const text of level) {
        if (isRegionName(text) !== OLD.test(text)) differences.push(text);
        checked += 1;
      }
      level = level.flatMap((text) => alphabet.map((char) => text + char));
    }
    expect(differences).toEqual([]);
    expect(checked).toBeGreaterThan(900000);
  });

  test.each([
    ['many short parts', `ab${'-a'.repeat(60000)}!`],
    ['one long part', `ab-${'a'.repeat(120000)}!`],
    ['long run of letters', 'a'.repeat(131072)],
    ['long run of hyphens', '-'.repeat(131072)],
  ])('refuses pathological input at once: %s', (_label, text) => {
    const started = Date.now();
    expect(isRegionName(text)).toBe(false);
    expect(Date.now() - started).toBeLessThan(500);
  });
});
