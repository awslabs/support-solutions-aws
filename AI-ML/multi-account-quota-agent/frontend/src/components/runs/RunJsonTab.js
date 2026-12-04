// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

import { useMemo } from 'react';
import { CodeView } from '@cloudscape-design/code-view';
import jsonHighlight from '@cloudscape-design/code-view/highlight/json';
import CopyToClipboard from '@cloudscape-design/components/copy-to-clipboard';
import Header from '@cloudscape-design/components/header';
import SpaceBetween from '@cloudscape-design/components/space-between';

// A long response would stretch the page, so the viewer scrolls inside a fixed-height region. Cloudscape has no prop for this.
const SCROLL_REGION = { maxHeight: 520, overflowY: 'auto' };
const CODE_LABELS = { lineNumberLabel: 'Line number', codeLabel: 'JSON' };

// The exact pipeline response for the selected run, highlighted and copyable.
export default function RunJsonTab({ run }) {
  const json = useMemo(() => JSON.stringify(run, null, 2), [run]);

  return (
    <SpaceBetween size="s">
      <Header
        variant="h3"
        description="The pipeline response. The ts field is added by the app when the response arrives."
        actions={
          <CopyToClipboard
            variant="button"
            copyButtonText="Copy JSON"
            copyButtonAriaLabel="Copy the raw JSON for this run"
            textToCopy={json}
            copySuccessText="JSON copied"
            copyErrorText="JSON could not be copied"
          />
        }
      >
        Raw JSON
      </Header>
      <div style={SCROLL_REGION} role="region" aria-label="Raw JSON for the selected run" tabIndex={0}>
        <CodeView content={json} highlight={jsonHighlight} lineNumbers wrapLines i18nStrings={CODE_LABELS} />
      </div>
    </SpaceBetween>
  );
}
