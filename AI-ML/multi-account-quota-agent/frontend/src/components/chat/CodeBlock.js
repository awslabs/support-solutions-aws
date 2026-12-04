// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

import React from 'react';
import CodeView from '@cloudscape-design/code-view/code-view';
import javascriptHighlight from '@cloudscape-design/code-view/highlight/javascript';
import jsonHighlight from '@cloudscape-design/code-view/highlight/json';
import pythonHighlight from '@cloudscape-design/code-view/highlight/python';
import shHighlight from '@cloudscape-design/code-view/highlight/sh';
import typescriptHighlight from '@cloudscape-design/code-view/highlight/typescript';
import yamlHighlight from '@cloudscape-design/code-view/highlight/yaml';
import CopyToClipboard from '@cloudscape-design/components/copy-to-clipboard';
import styles from './chat.module.css';

// Fenced code block language -> Cloudscape syntax highlighter. Other languages render without highlighting.
const HIGHLIGHTERS = {
  json: jsonHighlight,
  yaml: yamlHighlight,
  yml: yamlHighlight,
  sh: shHighlight,
  bash: shHighlight,
  shell: shHighlight,
  zsh: shHighlight,
  python: pythonHighlight,
  py: pythonHighlight,
  javascript: javascriptHighlight,
  js: javascriptHighlight,
  typescript: typescriptHighlight,
  ts: typescriptHighlight,
};

export default function CodeBlock({ code, language }) {
  const highlight = language ? HIGHLIGHTERS[language.toLowerCase()] : undefined;
  return (
    <div className={styles.codeBlock}>
      <CodeView
        content={code}
        highlight={highlight}
        ariaLabel={language ? `${language} code` : 'Code'}
        actions={
          <CopyToClipboard
            variant="icon"
            popoverRenderWithPortal
            textToCopy={code}
            copyButtonAriaLabel="Copy code"
            copySuccessText="Code copied"
            copyErrorText="Code failed to copy"
          />
        }
      />
    </div>
  );
}
