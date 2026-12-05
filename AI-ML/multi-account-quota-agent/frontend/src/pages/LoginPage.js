// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

// Sign-in page shown when there is no valid Cognito session.
import { useCallback, useEffect, useState } from 'react';
import Alert from '@cloudscape-design/components/alert';
import AppLayout from '@cloudscape-design/components/app-layout';
import Badge from '@cloudscape-design/components/badge';
import Box from '@cloudscape-design/components/box';
import Button from '@cloudscape-design/components/button';
import Container from '@cloudscape-design/components/container';
import ContentLayout from '@cloudscape-design/components/content-layout';
import Flashbar from '@cloudscape-design/components/flashbar';
import Header from '@cloudscape-design/components/header';
import SpaceBetween from '@cloudscape-design/components/space-between';
import { login } from '../lib/auth';
import { CONFIG } from '../lib/config';
import { brandLogoSrc } from '../lib/theme';

const HIGHLIGHTS = ['Ask in plain English', 'Forecast exhaustion', 'What-if checks', 'Gated increases'];

export const SESSION_EXPIRED_TEXT = 'Your session expired. Sign in again.';
// How long the "session expired" notice stays readable before the hosted sign-in starts.
export const EXPIRED_REDIRECT_MS = 3000;
const FLASH_I18N = { ariaLabel: 'Notifications', warningIconAriaLabel: 'Warning' };

// signInFailed is set by App.js when the browser came back from Cognito without a usable session.
// sessionExpired is set when a signed-in session could not be renewed; the notice is shown and the sign-in then starts by itself.
export default function LoginPage({ signInFailed = false, sessionExpired = false }) {
  const [configProblem, setConfigProblem] = useState(null);
  const { appName, tagline } = CONFIG.branding;

  const handleSignIn = useCallback(async () => {
    setConfigProblem(null);
    try {
      await login();
    } catch (err) {
      const message = err && err.message ? err.message : 'Sign-in could not be started';
      setConfigProblem(/[.!?]$/.test(message) ? message : `${message}.`);
    }
  }, []);

  useEffect(() => {
    if (!sessionExpired) return undefined;
    const timer = setTimeout(handleSignIn, EXPIRED_REDIRECT_MS);
    return () => clearTimeout(timer);
  }, [sessionExpired, handleSignIn]);

  return (
    <AppLayout
      navigationHide
      toolsHide
      contentType="default"
      headerVariant="high-contrast"
      notifications={
        sessionExpired ? (
          <Flashbar
            i18nStrings={FLASH_I18N}
            items={[
              {
                type: 'warning',
                content: SESSION_EXPIRED_TEXT,
                ariaRole: 'alert',
                action: <Button onClick={handleSignIn}>Sign in</Button>,
              },
            ]}
          />
        ) : undefined
      }
      content={
        <ContentLayout
          maxContentWidth={720}
          headerVariant="high-contrast"
          header={
            <Box padding={{ vertical: 'xxl' }}>
              <SpaceBetween size="m">
                <img src={brandLogoSrc} alt="" width="40" height="40" />
                <Header variant="h1" description={tagline}>
                  {appName}
                </Header>
              </SpaceBetween>
            </Box>
          }
        >
          <Container header={<Header variant="h2">Sign in</Header>}>
            <SpaceBetween size="l">
              {signInFailed && (
                <Alert type="warning" header="Sign-in did not complete">
                  Choose Sign in with Cognito to try again.
                </Alert>
              )}
              {configProblem && (
                <Alert type="error" header="Sign-in is not configured">
                  {configProblem} Add cognito.domain and cognito.clientId to /config.json, then reload the page.
                </Alert>
              )}
              <Box variant="p">
                Ask about your AWS service quotas in plain English, run a five-step check and test a planned change before you make it.
                Multi-Account Quota Agent reads quotas from Service Quotas and recent usage from CloudWatch.
              </Box>
              <Button variant="primary" onClick={handleSignIn}>
                Sign in with Cognito
              </Button>
              <SpaceBetween direction="horizontal" size="xs">
                {HIGHLIGHTS.map((text) => (
                  <Badge key={text}>{text}</Badge>
                ))}
              </SpaceBetween>
            </SpaceBetween>
          </Container>
        </ContentLayout>
      }
    />
  );
}
