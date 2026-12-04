// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

import React from 'react';
import ChatMessage, { LoadingMessage } from './ChatMessage';
import styles from './chat.module.css';

// The message list. Memoized so typing in the prompt input does not re-render every message.
const Conversation = React.memo(function Conversation({ messages, loading, onRetry, onResetSelection, listRef, noticeShownFor = -1 }) {
  // Messages have no id and the list only grows at the end, so the index is a stable key.
  return (
    <div ref={listRef} className={styles.messages}>
      {messages.map((message, index) => (
        <ChatMessage
          key={index}
          message={message}
          index={index}
          canRetry={index === messages.length - 1 && index > 0 && messages[index - 1].role === 'user'}
          onRetry={onRetry}
          onResetSelection={onResetSelection}
          selectionShownAbove={index === noticeShownFor}
        />
      ))}
      {loading && <LoadingMessage />}
    </div>
  );
});

export default Conversation;
