// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

// Slash commands, the Shortcuts menu items and the suggested prompts for the Chat page.

// A message that is exactly one of these commands is expanded before it is sent.
export const SLASH_COMMANDS = {
  '/scan': 'Run a live scan of all my AWS quotas using scan_live_quotas',
  '/health': 'Give me a quota_health_summary for what should I worry about today',
  '/predict': 'Predict exhaustion for my top at-risk quotas',
  '/throttle': 'Use analyze_throttle_events to find any throttling exceptions in the last 24h',
  '/whatif': 'I want to launch 50 m6i.xlarge instances; use what_if_simulation',
  '/regions': 'Use multi_region_rollup on my EC2 vCPU quota across all regions',
};

const SLOW = 'Can be slow: may pass the 29 second API Gateway limit';

// ButtonDropdown items. The description is shown through secondaryText, because the
// `description` item property of this Cloudscape version is deprecated and has no effect.
export const SHORTCUT_ITEMS = [
  { id: '/scan', text: '/scan', secondaryText: SLOW },
  { id: '/health', text: '/health', secondaryText: SLOW },
  { id: '/predict', text: '/predict', secondaryText: SLOW },
  { id: '/throttle', text: '/throttle', secondaryText: SLOW },
  { id: '/whatif', text: '/whatif', secondaryText: 'Fast' },
  { id: '/regions', text: '/regions', secondaryText: SLOW },
];

// Shown in the empty state. Selecting one sends it immediately.
export const SUGGESTED_PROMPTS = [
  {
    id: 'scan-lambda',
    text: 'Use scan_live_quotas for the lambda service with threshold_pct 0 and show usage against limit as a table.',
  },
  {
    id: 'predict-lambda',
    text: 'Use predict_exhaustion for service_code lambda, quota_code L-B99A9384 with 14 days of history and explain the confidence.',
  },
  {
    id: 'what-if',
    text: 'What if I launched 100 m6i.4xlarge instances in us-east-1 right now? Use what_if_simulation and tell me whether I would breach any quota.',
  },
  {
    id: 'increase',
    text: 'Request an increase for my Lambda concurrent executions quota (service_code lambda, quota_code L-B99A9384) to 2000.',
  },
];

// Returns the full prompt for a slash command, or the text unchanged for anything else.
// hasOwnProperty keeps inputs such as "constructor" from resolving to Object.prototype members.
export function expandSlashCommand(text) {
  const key = text.trim().toLowerCase();
  return Object.prototype.hasOwnProperty.call(SLASH_COMMANDS, key) ? SLASH_COMMANDS[key] : text.trim();
}
