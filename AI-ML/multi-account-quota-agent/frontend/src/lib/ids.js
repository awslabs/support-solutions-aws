// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

// Random identifiers for correlation ids, chat session ids and the PKCE verifier. Both server-side formats
// (^[A-Za-z0-9-]{8,64}$ for the correlation id, ^[A-Za-z0-9-]{8,100}$ for the session id) accept a UUID.
export function randomBytes(length) {
  const bytes = new Uint8Array(length);
  const cryptoApi = typeof window !== 'undefined' ? window.crypto : undefined;
  if (!cryptoApi || typeof cryptoApi.getRandomValues !== 'function') {
    throw new Error('This browser cannot generate secure random values.');
  }
  cryptoApi.getRandomValues(bytes);
  return bytes;
}

export function newId() {
  const bytes = randomBytes(16);
  bytes[6] = (bytes[6] & 0x0f) | 0x40; // version 4
  bytes[8] = (bytes[8] & 0x3f) | 0x80; // RFC 4122 variant
  const hex = Array.from(bytes, (b) => b.toString(16).padStart(2, '0')).join('');
  return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`;
}
