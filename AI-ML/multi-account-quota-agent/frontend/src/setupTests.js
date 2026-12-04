// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

// jsdom 16 has neither Web Crypto nor TextEncoder; Node supplies both.
import { webcrypto } from 'crypto';
import { TextEncoder } from 'util';

Object.defineProperty(window, 'crypto', { value: webcrypto, configurable: true });
if (!global.TextEncoder) global.TextEncoder = TextEncoder;

// Jest 27 does not read the "exports" map of @cloudscape-design/code-view, and its highlighters import editor CSS that the
// transform rules above leave unparsed. Tests that render a code view show the code without syntax highlighting.
jest.mock('@cloudscape-design/code-view/highlight/json', () => ({ __esModule: true, default: undefined }), { virtual: true });

// Several suites mount the whole console, which takes longer than Jest's 5 second default when the machine is busy (a CI runner
// shared with other jobs, a laptop running the Python suites at the same time). The limit only has to catch a test that hangs.
jest.setTimeout(30000);
