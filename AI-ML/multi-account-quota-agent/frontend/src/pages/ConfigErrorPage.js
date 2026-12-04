// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

// Shown when /config.json is missing or invalid, before any sign-in can happen.
import Alert from '@cloudscape-design/components/alert';
import AppLayout from '@cloudscape-design/components/app-layout';
import Box from '@cloudscape-design/components/box';
import Button from '@cloudscape-design/components/button';
import Container from '@cloudscape-design/components/container';
import ContentLayout from '@cloudscape-design/components/content-layout';
import CopyToClipboard from '@cloudscape-design/components/copy-to-clipboard';
import Header from '@cloudscape-design/components/header';
import SpaceBetween from '@cloudscape-design/components/space-between';
import { CodeView } from '@cloudscape-design/code-view';
import jsonHighlight from '@cloudscape-design/code-view/highlight/json';
import { CONFIG } from '../lib/config';

const EXAMPLE_CONFIG = `{
  "apiEndpoint": "https://REPLACE_ME.execute-api.us-east-1.amazonaws.com/prod",
  "cognito": {
    "domain": "https://REPLACE_ME.auth.us-east-1.amazoncognito.com",
    "clientId": "REPLACE_ME"
  }
}`;

export default function ConfigErrorPage({ message }) {
  return (
    <AppLayout
      navigationHide
      toolsHide
      contentType="default"
      content={
        <ContentLayout
          maxContentWidth={880}
          header={
            <Header variant="h1" description={`${CONFIG.branding.appName} reads its settings from /config.json when it starts.`}>
              Configuration error
            </Header>
          }
        >
          <SpaceBetween size="l">
            <Alert
              type="error"
              header="The /config.json file is missing or invalid"
              action={<Button onClick={() => window.location.reload()}>Reload</Button>}
            >
              {message || 'The file could not be loaded.'}
            </Alert>
            <Container header={<Header variant="h2">Expected content</Header>}>
              <SpaceBetween size="m">
                <Box variant="p">
                  Serve a JSON file at /config.json on the same host as this app. It holds the API endpoint, the Cognito hosted UI domain and
                  the app client ID. Create it from config.example.json in the frontend public folder before you build, or upload it to the
                  frontend bucket.
                </Box>
                <CodeView
                  content={EXAMPLE_CONFIG}
                  highlight={jsonHighlight}
                  ariaLabel="Example config.json"
                  actions={
                    <CopyToClipboard
                      variant="icon"
                      textToCopy={EXAMPLE_CONFIG}
                      copyButtonAriaLabel="Copy example config.json"
                      copySuccessText="Example copied"
                      copyErrorText="Example not copied"
                    />
                  }
                />
              </SpaceBetween>
            </Container>
          </SpaceBetween>
        </ContentLayout>
      }
    />
  );
}
