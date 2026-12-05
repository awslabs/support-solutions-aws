// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

// An error or warning that appears after the user pressed a button (a save that was refused, a registration that failed). The
// Cloudscape Alert is not a live region and focus stays on the button, so a screen reader would say nothing; the same words are
// also announced assertively. `children` is the text of the message.
import Alert from '@cloudscape-design/components/alert';
import LiveRegion from '@cloudscape-design/components/live-region';

export default function AnnouncedAlert({ children, header, ...props }) {
  const text = [header, typeof children === 'string' ? children : ''].filter(Boolean).join('. ');
  return (
    <div>
      <Alert header={header} {...props}>
        {children}
      </Alert>
      <LiveRegion assertive hidden>
        {text}
      </LiveRegion>
    </div>
  );
}
