// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

import React from 'react';
import Avatar from '@cloudscape-design/chat-components/avatar';
import ChatBubble from '@cloudscape-design/chat-components/chat-bubble';
import LoadingBar from '@cloudscape-design/chat-components/loading-bar';
import Alert from '@cloudscape-design/components/alert';
import Box from '@cloudscape-design/components/box';
import Button from '@cloudscape-design/components/button';
import CopyToClipboard from '@cloudscape-design/components/copy-to-clipboard';
import SpaceBetween from '@cloudscape-design/components/space-between';
import { SELECTION_REFUSED_CODE, USE_ALL_ACCOUNTS_TEXT } from '../../lib/accounts';
import { formatCostEstimate, shortId } from '../../lib/format';
import AuditTrailButton from '../audit/AuditTrailButton';
import { assistantName } from './assistant';
import { failureDetail, isFailureMessage } from './chatStore';
import MarkdownContent from './MarkdownContent';
import styles from './chat.module.css';

// Shown in place of the cost line when the model has no price (usage.cost_basis "price_not_set").
export const PRICE_NOT_SET_TEXT = 'Cost estimate: price not set';

// Shown under an answer that used fewer accounts than the selection matched.
export const selectionNote = ({ matched, used }) =>
  `Your selection matches ${matched} accounts. This answer uses the first ${used}. Choose an organizational unit to narrow it, or create a workload for scheduled coverage.`;

function AssistantAvatar({ loading = false }) {
  const name = assistantName();
  return <Avatar color="gen-ai" iconName="gen-ai" loading={loading} ariaLabel={name} tooltipText={name} />;
}

// What the user sent: outgoing bubble on the inline end, with the user avatar.
function UserMessage({ message, index }) {
  return (
    <div className={`${styles.row} ${styles.rowEnd}`}>
      <div className={`${styles.cell} ${styles.cellOutgoing}`}>
        <ChatBubble
          type="outgoing"
          align="end"
          ariaLabel={`You, message ${index + 1}`}
          avatar={<Avatar ariaLabel="You" tooltipText="You" />}
        >
          <span className={styles.userText}>{message.text}</span>
        </ChatBubble>
      </div>
    </div>
  );
}

// What the agent replied: incoming bubble with the Markdown reply, a copy action and the trace id.
function AgentMessage({ message, index, selectionShownAbove = false }) {
  return (
    <div className={styles.row}>
      <div className={`${styles.cell} ${styles.cellIncoming}`}>
        <ChatBubble
          type="incoming"
          ariaLabel={`${assistantName()}, message ${index + 1}`}
          avatar={<AssistantAvatar />}
          actions={
            <div className={styles.footer}>
              <CopyToClipboard
                variant="icon"
                popoverRenderWithPortal
                textToCopy={message.text}
                copyButtonAriaLabel="Copy response"
                copySuccessText="Response copied"
                copyErrorText="Response failed to copy"
              />
              {message.correlation_id && (
                <span className={styles.trace}>
                  <Box variant="small" color="text-body-secondary">
                    trace: {shortId(message.correlation_id)}
                  </Box>
                  <CopyToClipboard
                    variant="icon"
                    popoverRenderWithPortal
                    textToCopy={message.correlation_id}
                    copyButtonAriaLabel="Copy trace ID"
                    copySuccessText="Trace ID copied"
                    copyErrorText="Trace ID failed to copy"
                  />
                  <Box variant="small">
                    <AuditTrailButton correlationId={message.correlation_id} />
                  </Box>
                </span>
              )}
              {message.price_not_set ? (
                <Box variant="small" color="text-body-secondary">
                  {PRICE_NOT_SET_TEXT}
                </Box>
              ) : (
                typeof message.cost_usd === 'number' && (
                  <Box variant="small" color="text-body-secondary">
                    {formatCostEstimate(message.cost_usd)}
                  </Box>
                )
              )}
            </div>
          }
        >
          <SpaceBetween size="xs">
            <MarkdownContent text={message.text} />
            {message.selection && !selectionShownAbove && (
              <Box variant="small" color="text-body-secondary">
                {selectionNote(message.selection)}
              </Box>
            )}
          </SpaceBetween>
        </ChatBubble>
      </div>
    </div>
  );
}

// A request that failed. The most recent failure offers a retry of the message that came before it.
function FailureMessage({ message, canRetry, onRetry, onResetSelection }) {
  // A refused selection is not cured by asking again: the newest failure offers to ask again over every accessible account.
  const refused = message.code === SELECTION_REFUSED_CODE && Boolean(onResetSelection);
  return (
    <Alert
      type="error"
      statusIconAriaLabel="Error"
      header="Could not get a response"
      action={
        canRetry ? (
          refused ? (
            <Button onClick={onResetSelection}>{`${USE_ALL_ACCOUNTS_TEXT} and try again`}</Button>
          ) : (
            <Button onClick={onRetry}>Try again</Button>
          )
        ) : undefined
      }
    >
      {failureDetail(message)}
    </Alert>
  );
}

const ChatMessage = React.memo(function ChatMessage({ message, index, canRetry, onRetry, onResetSelection, selectionShownAbove = false }) {
  if (message.role === 'user') return <UserMessage message={message} index={index} />;
  if (isFailureMessage(message)) return <FailureMessage message={message} canRetry={canRetry} onRetry={onRetry} onResetSelection={onResetSelection} />;
  return <AgentMessage message={message} index={index} selectionShownAbove={selectionShownAbove} />;
});

export default ChatMessage;

// Shown while the request is running: loading avatar, label and the generative AI loading bar.
export function LoadingMessage() {
  const label = 'Generating a response';
  return (
    <div className={styles.row}>
      <div className={`${styles.cell} ${styles.cellIncoming}`}>
        <ChatBubble type="incoming" ariaLabel={`${assistantName()}: ${label}`} avatar={<AssistantAvatar loading />}>
          <SpaceBetween size="xs">
            <Box color="text-status-inactive">{label}</Box>
            <LoadingBar variant="gen-ai" />
          </SpaceBetween>
        </ChatBubble>
      </div>
    </div>
  );
}
