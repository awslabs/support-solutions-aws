// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

import { adoptSessionOwner, clearSessionId, deleteServerSession, getSessionId, rotateSessionId } from '../session';
import { configure, jsonResponse, storeTokens } from '../../testing/helpers';

const SERVER_FORMAT = /^[A-Za-z0-9-]{8,100}$/;

beforeEach(() => {
  localStorage.clear();
  sessionStorage.clear();
  configure();
  storeTokens();
  global.fetch = jest.fn();
});

describe('session id', () => {
  test('is created once per tab, matches the server format and is stable', () => {
    const first = getSessionId();
    expect(first).toMatch(SERVER_FORMAT);
    expect(getSessionId()).toBe(first);
    expect(sessionStorage.getItem('qs_session_id')).toBe(first);
  });

  test('rotating gives a new id; clearing removes it and its owner', () => {
    const first = getSessionId();
    adoptSessionOwner('u-1');
    const second = rotateSessionId();
    expect(second).not.toBe(first);
    expect(getSessionId()).toBe(second);
    clearSessionId();
    expect(sessionStorage.getItem('qs_session_id')).toBeNull();
    expect(adoptSessionOwner('u-1')).toBe(true); // the owner was cleared too
  });
});

describe('adoptSessionOwner', () => {
  test('reports true when the tab belonged to someone else and false for the same person', () => {
    expect(adoptSessionOwner('u-1')).toBe(true); // first sign-in on a fresh tab: nothing to keep
    expect(adoptSessionOwner('u-1')).toBe(false);
    expect(adoptSessionOwner('u-2')).toBe(true);
    expect(adoptSessionOwner('u-2')).toBe(false);
  });
});

describe('deleteServerSession', () => {
  test('calls DELETE /session/{id} with the id encoded', async () => {
    fetch.mockResolvedValue(jsonResponse(undefined, { status: 204 }));
    await deleteServerSession('abc/def');
    expect(fetch.mock.calls[0][0]).toBe('https://api.example.com/prod/session/abc%2Fdef');
    expect(fetch.mock.calls[0][1].method).toBe('DELETE');
  });

  test('a session the server does not know counts as deleted', async () => {
    fetch.mockResolvedValue(jsonResponse({ error: 'not_found' }, { status: 404 }));
    await expect(deleteServerSession('abc-12345678')).resolves.toBeUndefined();
  });

  test('any other failure is thrown with a readable message and the reference', async () => {
    fetch.mockResolvedValue(jsonResponse({ error: 'internal', message: 'Could not delete the session', correlation_id: 'srv-12345678' }, { status: 500 }));
    await expect(deleteServerSession('abc-12345678')).rejects.toMatchObject({
      status: 500,
      correlationId: 'srv-12345678',
      message: 'Could not delete the session. Reference: srv-12345678.',
    });
  });
});
