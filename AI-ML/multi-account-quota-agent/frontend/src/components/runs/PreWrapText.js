// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

import Box from '@cloudscape-design/components/box';

// The only inline style in the Runs page: Box has no white-space prop and the report summary is multi-line text.
const PRE_WRAP = { whiteSpace: 'pre-wrap' };

export default function PreWrapText({ children }) {
  return (
    <Box>
      <span style={PRE_WRAP}>{children}</span>
    </Box>
  );
}
