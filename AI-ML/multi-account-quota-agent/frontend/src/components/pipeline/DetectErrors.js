// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

// Warning listing the per-service and per-quota errors the Detect step collected while reading quotas.
import Alert from '@cloudscape-design/components/alert';
import ExpandableSection from '@cloudscape-design/components/expandable-section';
import SpaceBetween from '@cloudscape-design/components/space-between';
import TextContent from '@cloudscape-design/components/text-content';
import { detectErrorText } from '../../lib/format';

// A long list sits behind an expander so it does not push the results off screen.
const INLINE_LIMIT = 3;

/**
 * @param {Array} errors detect.errors. Renders nothing when there are none.
 */
export default function DetectErrors({ errors }) {
  if (!Array.isArray(errors) || errors.length === 0) return null;
  const texts = errors.map(detectErrorText);
  const list = (
    <TextContent>
      <ul>
        {texts.map((text, index) => (
          <li key={index}>{text}</li>
        ))}
      </ul>
    </TextContent>
  );
  return (
    <Alert type="warning" header={`Detect reported ${errors.length} ${errors.length === 1 ? 'error' : 'errors'}`} statusIconAriaLabel="Warning">
      <SpaceBetween size="xs">
        <span>Some quotas or services could not be read, so the results below may be incomplete.</span>
        {texts.length > INLINE_LIMIT ? (
          <ExpandableSection variant="footer" headerText={`Show all ${texts.length} errors`}>
            {list}
          </ExpandableSection>
        ) : (
          list
        )}
      </SpaceBetween>
    </Alert>
  );
}
