// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

import Box from '@cloudscape-design/components/box';

export const noop = () => {};

// Default for the statusColors prop: an empty map means the charts use the Cloudscape default palette.
export const NO_COLORS = Object.freeze({});

// Content for the empty and noMatch slots of the Cloudscape chart components.
export function ChartMessage({ heading, description }) {
  return (
    <Box textAlign="center" color="inherit">
      <Box variant="strong" display="block" color="inherit">
        {heading}
      </Box>
      <Box variant="p" color="inherit">
        {description}
      </Box>
    </Box>
  );
}

export const NO_MATCH_MESSAGE = <ChartMessage heading="No matching data" description="There is no data to display for the current filter." />;

// Shared strings for the chart status states. Each chart overrides errorText with its own wording.
export const CHART_STATUS_TEXT = {
  loadingText: 'Loading chart',
  recoveryText: 'Run pipeline',
};

export const CHART_DISMISS_LABEL = 'Dismiss';
export const CHART_LEGEND_LABEL = 'Legend';
