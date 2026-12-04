// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

import { CONFIG } from '../../lib/config';

// The name shown for the assistant (avatar label, welcome text). CONFIG is filled from /config.json at boot.
export const assistantName = () => CONFIG.branding.appName || 'Multi-Account Quota Agent';
