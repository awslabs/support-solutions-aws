// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

import Box from '@cloudscape-design/components/box';
import Button from '@cloudscape-design/components/button';
import Container from '@cloudscape-design/components/container';

// Page-level empty state following the Cloudscape pattern: centered heading, short explanation, one call to action.
// Pass onAction for an in-page handler or actionHref for a link; with neither, no button is shown.
export default function EmptyState({ heading, description, actionText, onAction, actionHref }) {
  const hasAction = Boolean(onAction || actionHref);
  return (
    <Container>
      <Box textAlign="center" color="inherit" padding={{ vertical: 'xl' }}>
        <Box variant="strong" display="block" color="inherit">
          {heading}
        </Box>
        <Box variant="p" color="inherit" padding={{ bottom: hasAction ? 's' : 'n' }}>
          {description}
        </Box>
        {hasAction && (
          <Button href={actionHref} onClick={onAction}>
            {actionText}
          </Button>
        )}
      </Box>
    </Container>
  );
}
