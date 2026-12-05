// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

import React, { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import Box from '@cloudscape-design/components/box';
import Button from '@cloudscape-design/components/button';
import ButtonDropdown from '@cloudscape-design/components/button-dropdown';
import Container from '@cloudscape-design/components/container';
import ContentLayout from '@cloudscape-design/components/content-layout';
import FormField from '@cloudscape-design/components/form-field';
import Header from '@cloudscape-design/components/header';
import LiveRegion from '@cloudscape-design/components/live-region';
import PromptInput from '@cloudscape-design/components/prompt-input';
import SpaceBetween from '@cloudscape-design/components/space-between';
import AccountSelector from '../components/accounts/AccountSelector';
import SelectionNotice, { RemovedSelectionNotice } from '../components/accounts/SelectionNotice';
import { useAccountDirectory } from '../components/accounts/AccountDirectory';
import { SELECT_ALL } from '../lib/accounts';
import { clearChat, isFailureMessage, retryLast, sendMessage, useChatState } from '../components/chat/chatStore';
import ChatWelcome from '../components/chat/ChatWelcome';
import { SHORTCUT_ITEMS } from '../components/chat/commands';
import Conversation from '../components/chat/Conversation';
import { useWorkloadDirectory } from '../components/workloads/WorkloadDirectory';
import WorkloadSelector from '../components/workloads/WorkloadSelector';
import styles from '../components/chat/chat.module.css';

const DISCLAIMER_ID = 'chat-disclaimer';
const PROMPT_I18N = { actionButtonAriaLabel: 'Submit prompt' };
const BUSY_REASON = 'A response is being generated';
const WORKLOAD_DECIDES_ACCOUNTS = 'The workload decides the accounts.';

// The index of the newest agent message, or -1.
const lastAgentIndex = (messages) => {
  for (let index = messages.length - 1; index >= 0; index -= 1) if (messages[index].role === 'agent') return index;
  return -1;
};

const workloadIdOf = (workload) => (workload ? workload.workloadId || workload.workload_id || '' : '');

// The workload a question is scoped to. The selection is kept per user and can name a workload that was deleted since, or
// that this user can no longer see: once the list has loaded, an id it does not contain is ignored instead of sent (the server
// would answer 404). While the list loads, or when it could not be loaded, the stored choice is trusted.
export function scopeOf({ workloads, loading, error, selectedId }) {
  if (!selectedId) return { id: '', name: '' };
  const found = (workloads || []).find((workload) => workloadIdOf(workload) === selectedId);
  if (found) return { id: selectedId, name: found.name || selectedId };
  if (loading || error) return { id: selectedId, name: selectedId };
  return { id: '', name: '' };
}

// Chat with the Multi-Account Quota Agent: POST /query, Markdown replies, slash commands, history in sessionStorage.
export default function ChatPage({ notify }) {
  const { messages, loading } = useChatState();
  const { requestAccounts, setSelection } = useAccountDirectory();
  const workloadDirectory = useWorkloadDirectory();
  const { workloads, loading: workloadsLoading, error: workloadsError, selectedId, setSelectedId } = workloadDirectory;
  const scope = useMemo(
    () => scopeOf({ workloads, loading: workloadsLoading, error: workloadsError, selectedId }),
    [workloads, workloadsLoading, workloadsError, selectedId]
  );
  // The truncation notice of the account directory describes the newest answer: its reply carries the
  // `selection` block when the selection matched more accounts than one answer may use.
  const lastSelection = useMemo(() => {
    const newest = [...messages].reverse().find((message) => message.role === 'agent');
    return newest && newest.selection ? { ...newest.selection, truncated: true } : null;
  }, [messages]);
  const [clearing, setClearing] = useState(false);
  const [input, setInput] = useState('');
  const [announcement, setAnnouncement] = useState('');
  const [focusRequest, setFocusRequest] = useState(0);
  const promptRef = useRef(null);
  const regionRef = useRef(null);
  const listRef = useRef(null);
  const wasLoading = useRef(loading);

  const send = useCallback(
    (text) => {
      if (sendMessage(text, notify, requestAccounts, scope.id)) setInput('');
    },
    [notify, requestAccounts, scope.id]
  );

  const retry = useCallback(() => {
    retryLast(notify, requestAccounts, scope.id);
  }, [notify, requestAccounts, scope.id]);

  // The selection was refused (an organization or unit without a usable account): ask the same question over every accessible account.
  const resetSelectionAndRetry = useCallback(() => {
    setSelection([SELECT_ALL]);
    retryLast(notify, [SELECT_ALL], scope.id);
  }, [notify, scope.id, setSelection]);

  // Deletes the server-side conversation first; the chat is cleared here even when that fails, and the user is told.
  const handleClear = useCallback(async () => {
    setClearing(true);
    try {
      const problem = await clearChat();
      if (problem) {
        notify({ type: 'warning', content: `The chat was cleared here, but the saved conversation could not be deleted on the server. ${problem}` });
      }
    } finally {
      setClearing(false);
      setFocusRequest((count) => count + 1);
    }
  }, [notify]);

  // A shortcut puts its slash command in the prompt input; it is expanded when the user sends it.
  const handleShortcut = useCallback(({ detail }) => {
    setInput(detail.id);
    setFocusRequest((count) => count + 1);
  }, []);

  useEffect(() => {
    if (focusRequest) promptRef.current?.focus();
  }, [focusRequest]);

  // Keep the newest message in view: its top is aligned with the top of the region, which is the bottom
  // of the conversation for a short message and the start of the reply for a long one.
  useLayoutEffect(() => {
    const region = regionRef.current;
    const newest = listRef.current && listRef.current.lastElementChild;
    if (!region || !newest) return;
    region.scrollTop += newest.getBoundingClientRect().top - region.getBoundingClientRect().top;
  }, [messages, loading]);

  // Announce the start and the end of a request, and give the keyboard back to the prompt input.
  useEffect(() => {
    if (loading === wasLoading.current) return;
    wasLoading.current = loading;
    if (loading) {
      setAnnouncement('Generating a response');
      return;
    }
    const last = messages[messages.length - 1];
    setAnnouncement(last && isFailureMessage(last) ? 'The request did not complete' : 'Response received');
    const active = document.activeElement;
    if (!active || active === document.body) promptRef.current?.focus();
  }, [loading, messages]);

  return (
    <ContentLayout
      header={
        <Header
          variant="h1"
          description="Ask about your quotas in plain English. Answers use Service Quotas and CloudWatch data of the accounts you choose. Quota lists can be up to 4 hours old by default; usage is read when you ask."
          actions={
            <SpaceBetween direction="horizontal" size="xs">
              <WorkloadSelector selectedId={scope.id} onChange={setSelectedId} allLabel="No workload" disabled={loading} />
              <FormField constraintText={scope.id ? WORKLOAD_DECIDES_ACCOUNTS : undefined}>
                <AccountSelector disabled={loading || Boolean(scope.id)} />
              </FormField>
              <ButtonDropdown
                items={SHORTCUT_ITEMS}
                onItemClick={handleShortcut}
                disabled={loading}
                disabledReason={BUSY_REASON}
              >
                Shortcuts
              </ButtonDropdown>
              <Button
                onClick={handleClear}
                loading={clearing}
                loadingText="Clearing"
                disabled={loading || clearing || messages.length === 0}
                disabledReason={loading ? BUSY_REASON : 'There are no messages to clear'}
              >
                Clear chat
              </Button>
            </SpaceBetween>
          }
        >
          Chat
        </Header>
      }
    >
      <Container
        header={
          scope.id ? (
            <Box variant="small" color="text-body-secondary">
              {`Scoped to the workload "${scope.name}": answers cover its services, accounts and Regions.`}
            </Box>
          ) : undefined
        }
        footer={
          <SpaceBetween size="xs">
            <PromptInput
              ref={promptRef}
              value={input}
              onChange={({ detail }) => setInput(detail.value)}
              onAction={({ detail }) => send(detail.value)}
              actionButtonIconName="send"
              i18nStrings={PROMPT_I18N}
              ariaLabel="Ask about your quotas"
              ariaDescribedby={DISCLAIMER_ID}
              placeholder="Ask about your quotas, or type /health"
              disabled={loading}
              disableActionButton={!input.trim()}
              maxRows={6}
            />
            <div id={DISCLAIMER_ID}>
              <Box variant="small" color="text-body-secondary">
                AI-generated answers can be wrong. Check important numbers in the Service Quotas console.
              </Box>
            </div>
          </SpaceBetween>
        }
      >
        <RemovedSelectionNotice />
        <SelectionNotice selection={lastSelection} />
        <div
          ref={regionRef}
          className={`${styles.region} ${messages.length === 0 ? styles.regionEmpty : ''}`}
          role="region"
          aria-label="Conversation"
          tabIndex={0}
        >
          {messages.length === 0 ? (
            <ChatWelcome onPrompt={send} />
          ) : (
            <Conversation messages={messages} loading={loading} onRetry={retry} onResetSelection={resetSelectionAndRetry} listRef={listRef} noticeShownFor={lastSelection ? lastAgentIndex(messages) : -1} />
          )}
        </div>
        <LiveRegion hidden>{announcement}</LiveRegion>
      </Container>
    </ContentLayout>
  );
}
