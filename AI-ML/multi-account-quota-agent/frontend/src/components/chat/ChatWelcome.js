// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

import React from 'react';
import SupportPromptGroup from '@cloudscape-design/chat-components/support-prompt-group';
import Box from '@cloudscape-design/components/box';
import Grid from '@cloudscape-design/components/grid';
import SpaceBetween from '@cloudscape-design/components/space-between';
import { assistantName } from './assistant';
import { SUGGESTED_PROMPTS } from './commands';
import styles from './chat.module.css';

// Shown until the first message: a welcome and prompts that are sent as soon as they are selected.
export default function ChatWelcome({ onPrompt }) {
  const handleItemClick = ({ detail }) => {
    const prompt = SUGGESTED_PROMPTS.find((item) => item.id === detail.id);
    if (prompt) onPrompt(prompt.text);
  };

  return (
    <div className={styles.empty}>
      <Grid gridDefinition={[{ colspan: { default: 12, m: 10, l: 8 }, offset: { m: 1, l: 2 } }]}>
        <Box padding={{ vertical: 'xl' }}>
          <SpaceBetween size="l">
            <SpaceBetween size="xxs">
              <Box variant="h2">Welcome to {assistantName()}</Box>
              <Box color="text-body-secondary">
                Type a question, or select one of the suggestions. Slash commands such as /health are also available
                from the Shortcuts menu.
              </Box>
            </SpaceBetween>
            <SpaceBetween size="xs">
              <Box variant="h3">Try asking</Box>
              <SupportPromptGroup ariaLabel="Try asking" items={SUGGESTED_PROMPTS} onItemClick={handleItemClick} />
            </SpaceBetween>
          </SpaceBetween>
        </Box>
      </Grid>
    </div>
  );
}
