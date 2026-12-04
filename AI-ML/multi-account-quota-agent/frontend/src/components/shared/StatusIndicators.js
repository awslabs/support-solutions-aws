// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

// StatusIndicator with the label and type for a domain value, so every page shows a status as the same pair.
import StatusIndicator from '@cloudscape-design/components/status-indicator';
import {
  actionLabel,
  actionStatusType,
  exhaustionIndicator,
  quotaStatusLabel,
  quotaStatusType,
  severityLabel,
  severityType,
} from '../../lib/format';

// status is a quota status from Detect: ERROR, WARN or WATCH.
export function QuotaStatusIndicator({ status }) {
  return <StatusIndicator type={quotaStatusType(status)}>{quotaStatusLabel(status)}</StatusIndicator>;
}

// severity is the report severity: CRITICAL, WARNING or HEALTHY.
export function SeverityIndicator({ severity }) {
  return <StatusIndicator type={severityType(severity)}>{severityLabel(severity)}</StatusIndicator>;
}

// action is an Act step action name such as increase_recommended.
export function ActionIndicator({ action }) {
  return <StatusIndicator type={actionStatusType(action)}>{actionLabel(action)}</StatusIndicator>;
}

// prediction is one entry of the Predict step.
export function ExhaustionIndicator({ prediction }) {
  const { type, label } = exhaustionIndicator(prediction);
  return <StatusIndicator type={type}>{label}</StatusIndicator>;
}
